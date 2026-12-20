import datetime
import io
import shutil
import tempfile
from pathlib import Path
from unittest import mock, skipUnless

import openpyxl
import requests
from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.admin.sites import AdminSite
from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import resolve, reverse
from django.utils import timezone
from django.utils.text import slugify
from PIL import Image as PILImage

from account.models import Address
from shop.models import Category, Product

from . import views
from .admin import OrderAdmin
from .forms import (
    OrderCreateForm,
    OrderStatusForm,
    PhoneVerificationForm,
    ReturnRequestForm,
    validate_phone_number,
)
from .models import (
    Coupon,
    Order,
    OrderItem,
    ReturnImage,
    ReturnRequest,
    Transaction,
)
from .services import notify_order_status_change

User = get_user_model()

PASSWORD = 'Sup3r-Secret-Pass!'


# ----------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------
def make_user(phone='09121110000', **extra):
    extra.setdefault('first_name', 'Ali')
    extra.setdefault('last_name', 'Ahmadi')
    return User.objects.create_user(phone=phone, password=PASSWORD, **extra)


def make_product(name='Phone A', price=10000, off=0, inventory=10, weight=100):
    category, _ = Category.objects.get_or_create(name='Phones', defaults={'slug': 'phones'})
    product = Product.objects.create(
        category=category, name=name, slug=slugify(name), description='Description',
        inventory=inventory, price=price, off=off, weight=weight,
    )
    Product.objects.filter(pk=product.pk).update(new_price=price - off)
    product.refresh_from_db()
    return product


def make_order(buyer, paid=False, **extra):
    data = {
        'buyer': buyer,
        'first_name': 'Ali',
        'last_name': 'Ahmadi',
        'phone': '09121110000',
        'address': 'Valiasr St, No. 1',
        'postcode': '1234567890',
        'province': 'Tehran',
        'city': 'Tehran',
        'paid': paid,
    }
    data.update(extra)
    return Order.objects.create(**data)


def add_item(order, product, quantity=1, price=None, weight=None):
    return OrderItem.objects.create(
        order=order,
        product=product,
        quantity=quantity,
        price=product.new_price if price is None else price,
        weight=product.weight if weight is None else weight,
    )


def make_coupon(percent=10, **override):
    now = timezone.now()
    data = {
        'code': 'OFF10',
        'discount_percent': percent,
        'valid_from': now - datetime.timedelta(days=1),
        'valid_to': now + datetime.timedelta(days=1),
        'is_active': True,
    }
    data.update(override)
    return Coupon.objects.create(**data)


def age_order(order, days):
    Order.objects.filter(pk=order.pk).update(
        created_at=timezone.now() - datetime.timedelta(days=days)
    )
    order.refresh_from_db()


def make_return_request(item, user, status=ReturnRequest.Status.PENDING):
    return ReturnRequest.objects.create(
        order_item=item, user=user, reason='This item is broken', status=status,
    )


def png_file(name='photo.png'):
    buffer = io.BytesIO()
    PILImage.new('RGB', (10, 10), 'red').save(buffer, 'PNG')
    return SimpleUploadedFile(name, buffer.getvalue(), content_type='image/png')


def fake_response(payload, status_code=200):
    response = mock.Mock()
    response.status_code = status_code
    response.json.return_value = payload
    return response


def message_levels(response):
    return [m.level for m in get_messages(response.wsgi_request)]


def message_texts(response):
    return [str(m) for m in get_messages(response.wsgi_request)]


def set_session(client, **values):
    session = client.session
    for key, value in values.items():
        session[key] = value
    session.save()


def future(minutes=2):
    return (timezone.now() + datetime.timedelta(minutes=minutes)).isoformat()


def login_redirect_url(url):
    return f"{reverse('account:login')}?next={url}"


def order_data(**override):
    data = {
        'first_name': 'Ali',
        'last_name': 'Ahmadi',
        'phone': '09121110000',
        'address': 'Valiasr St, No. 1',
        'postcode': '1234567890',
        'province': 'Tehran',
        'city': 'Tehran',
    }
    data.update(override)
    return data


# ----------------------------------------------------------------------
# Models
# ----------------------------------------------------------------------
class CouponModelTests(TestCase):
    def test_is_valid_for_active_coupon_inside_period(self):
        self.assertTrue(make_coupon().is_valid)

    def test_inactive_coupon_is_not_valid(self):
        self.assertFalse(make_coupon(is_active=False).is_valid)

    def test_expired_coupon_is_not_valid(self):
        now = timezone.now()
        coupon = make_coupon(valid_from=now - datetime.timedelta(days=3),
                             valid_to=now - datetime.timedelta(days=1))
        self.assertFalse(coupon.is_valid)

    def test_not_started_coupon_is_not_valid(self):
        now = timezone.now()
        coupon = make_coupon(valid_from=now + datetime.timedelta(days=1),
                             valid_to=now + datetime.timedelta(days=3))
        self.assertFalse(coupon.is_valid)

    def test_clean_rejects_percent_above_100(self):
        now = timezone.now()
        coupon = Coupon(code='X', discount_percent=101, valid_from=now,
                        valid_to=now + datetime.timedelta(days=1))
        with self.assertRaises(ValidationError) as ctx:
            coupon.clean()
        self.assertIn('discount_percent', ctx.exception.message_dict)

    def test_clean_rejects_end_before_start(self):
        now = timezone.now()
        coupon = Coupon(code='X', discount_percent=10, valid_from=now,
                        valid_to=now - datetime.timedelta(days=1))
        with self.assertRaises(ValidationError) as ctx:
            coupon.clean()
        self.assertIn('valid_to', ctx.exception.message_dict)

    def test_clean_accepts_valid_coupon(self):
        now = timezone.now()
        Coupon(code='X', discount_percent=100, valid_from=now,
               valid_to=now + datetime.timedelta(days=1)).clean()

    def test_code_is_unique(self):
        make_coupon(code='SAME')
        with self.assertRaises(IntegrityError), transaction.atomic():
            make_coupon(code='SAME')

    def test_str(self):
        self.assertEqual(str(make_coupon(10, code='OFF10')), 'Coupon #OFF10 - 10%')


class OrderModelTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.order = make_order(self.user)

    def test_defaults_and_str(self):
        self.assertFalse(self.order.paid)
        self.assertEqual(self.order.status, Order.Status.PENDING)
        self.assertEqual(self.order.discount_percent, 0)
        self.assertEqual(str(self.order), f'order {self.order.id}')

    def test_totals_with_discount(self):
        add_item(self.order, make_product('A', price=10000, weight=300), quantity=2)
        add_item(self.order, make_product('B', price=5001, weight=450), quantity=1)
        self.order.discount_percent = 10
        self.order.save()

        self.assertEqual(self.order.get_total_cost(), 25001)
        # 25001 * 10 // 100
        self.assertEqual(self.order.get_discount(), 2500)
        # وزن کل 1050 گرم -> 30000
        self.assertEqual(self.order.get_post_cost(), 30000)
        self.assertEqual(self.order.get_final_cost(), 25001 - 2500 + 30000)

    def test_total_of_empty_order_is_zero(self):
        self.assertEqual(self.order.get_total_cost(), 0)

    def test_post_cost_tiers(self):
        cases = [(0, 20000), (999, 20000), (1000, 30000), (1999, 30000), (2000, 50000)]
        for weight, expected in cases:
            with self.subTest(weight=weight):
                order = make_order(self.user)
                if weight:
                    add_item(order, make_product(f'P{weight}'), weight=weight)
                self.assertEqual(order.get_post_cost(), expected)

    def test_can_return_rules(self):
        paid_new = make_order(self.user, paid=True)
        unpaid = make_order(self.user, paid=False)
        paid_2_days = make_order(self.user, paid=True)
        paid_4_days = make_order(self.user, paid=True)
        age_order(paid_2_days, 2)
        age_order(paid_4_days, 4)

        self.assertTrue(paid_new.can_return)
        self.assertFalse(unpaid.can_return)
        self.assertTrue(paid_2_days.can_return)
        self.assertFalse(paid_4_days.can_return)

    def test_authority_must_be_unique_but_null_is_allowed_many_times(self):
        make_order(self.user, authority=None)
        make_order(self.user, authority=None)
        make_order(self.user, authority='A1')
        with self.assertRaises(IntegrityError), transaction.atomic():
            make_order(self.user, authority='A1')

    def test_order_survives_user_deletion(self):
        self.user.delete()
        self.order.refresh_from_db()
        self.assertIsNone(self.order.buyer)

    def test_orders_are_ordered_newest_first(self):
        newer = make_order(self.user)
        age_order(self.order, 1)
        self.assertEqual(list(Order.objects.all()), [newer, self.order])


class OrderItemModelTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.order = make_order(self.user, paid=True)
        self.item = add_item(self.order, make_product(price=10000, weight=300), quantity=2)

    def test_cost_and_weight(self):
        self.assertEqual(self.item.get_cost(), 20000)
        self.assertEqual(self.item.get_weight(), 600)

    def test_str_is_id(self):
        self.assertEqual(str(self.item), str(self.item.id))

    def test_can_request_return_when_order_is_returnable_and_no_request(self):
        self.assertTrue(self.item.can_request_return)

    def test_cannot_request_return_when_pending_or_approved_request_exists(self):
        for status in (ReturnRequest.Status.PENDING, ReturnRequest.Status.APPROVED):
            with self.subTest(status=status):
                self.client = self.client_class()
                self.client.force_login(self.user)
                ReturnRequest.objects.all().delete()
                make_return_request(self.item, self.user, status)
                self.assertFalse(self.item.can_request_return)

    def test_can_request_return_again_after_rejection(self):
        make_return_request(self.item, self.user, ReturnRequest.Status.REJECTED)
        self.assertTrue(self.item.can_request_return)

    def test_cannot_request_return_when_order_is_not_returnable(self):
        age_order(self.order, 10)
        self.assertFalse(self.item.can_request_return)

    def test_deleting_order_deletes_items(self):
        self.order.delete()
        self.assertEqual(OrderItem.objects.count(), 0)


class TransactionAndReturnModelTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.order = make_order(self.user, paid=True)
        self.product = make_product('Phone A')
        self.item = add_item(self.order, self.product)

    def test_gateway_transaction_id_is_unique(self):
        Transaction.objects.create(gateway_transaction_id='111', order=self.order, price=1)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Transaction.objects.create(gateway_transaction_id='111', order=self.order, price=1)

    def test_return_request_defaults_and_str(self):
        request = make_return_request(self.item, self.user)
        self.assertEqual(request.status, ReturnRequest.Status.PENDING)
        self.assertEqual(str(request), f'Return #{request.id} - Phone A')

    def test_return_image_str(self):
        request = make_return_request(self.item, self.user)
        image = ReturnImage.objects.create(return_request=request, image='return_images/x.png')
        self.assertEqual(str(image), f'Image for return #{request.id}')

    def test_order_item_with_return_request_is_protected(self):
        make_return_request(self.item, self.user)
        with self.assertRaises(ProtectedError):
            self.item.delete()

    def test_return_requests_are_deleted_with_user(self):
        make_return_request(self.item, self.user)
        # buyer برای سفارش SET_NULL است ولی مرجوعی‌ها CASCADE
        self.user.delete()
        self.assertEqual(ReturnRequest.objects.count(), 0)


# ----------------------------------------------------------------------
# Forms
# ----------------------------------------------------------------------
class PhoneValidationTests(SimpleTestCase):
    def test_valid_phone_is_returned(self):
        self.assertEqual(validate_phone_number('09121110000'), '09121110000')

    def test_invalid_phones_raise(self):
        for phone in ['abc', '0912111000', '091211100000', '08121110000', '0912111000a']:
            with self.subTest(phone=phone):
                with self.assertRaises(forms.ValidationError):
                    validate_phone_number(phone)


class PhoneVerificationFormTests(SimpleTestCase):
    def test_valid(self):
        self.assertTrue(PhoneVerificationForm({'phone': '09121110000'}).is_valid())

    def test_invalid(self):
        form = PhoneVerificationForm({'phone': '123'})
        self.assertFalse(form.is_valid())
        self.assertIn('phone', form.errors)

    def test_phone_is_required(self):
        self.assertFalse(PhoneVerificationForm({}).is_valid())


class OrderCreateFormTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.other_user = make_user('09122220000')
        self.address = Address.objects.create(
            user=self.user, title='Home', province='Fars', city='Shiraz',
            address='Street 5', postal_code='7134567890',
        )

    def test_valid_with_manual_address(self):
        form = OrderCreateForm(order_data(), user=self.user)
        self.assertTrue(form.is_valid(), form.errors)

    def test_manual_address_fields_are_required_without_saved_address(self):
        form = OrderCreateForm(order_data(address='', postcode='', province='', city=''),
                               user=self.user)
        self.assertFalse(form.is_valid())
        for field in ('address', 'postcode', 'province', 'city'):
            self.assertIn(field, form.errors)

    def test_saved_address_fills_the_address_fields(self):
        form = OrderCreateForm(
            order_data(address='', postcode='', province='', city='',
                       saved_address=self.address.pk),
            user=self.user,
        )
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data['address'], 'Street 5')
        self.assertEqual(form.cleaned_data['postcode'], '7134567890')
        self.assertEqual(form.cleaned_data['province'], 'Fars')
        self.assertEqual(form.cleaned_data['city'], 'Shiraz')
        order = form.save(commit=False)
        self.assertEqual(order.address, 'Street 5')

    def test_saved_address_overrides_typed_address(self):
        form = OrderCreateForm(order_data(saved_address=self.address.pk), user=self.user)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data['city'], 'Shiraz')

    def test_address_of_another_user_is_rejected(self):
        other_address = Address.objects.create(
            user=self.other_user, title='X', province='P', city='C',
            address='A', postal_code='1111111111',
        )
        form = OrderCreateForm(order_data(saved_address=other_address.pk), user=self.user)
        self.assertFalse(form.is_valid())
        self.assertIn('saved_address', form.errors)

    def test_without_user_no_saved_address_is_available(self):
        form = OrderCreateForm(order_data(saved_address=self.address.pk))
        self.assertFalse(form.is_valid())
        self.assertIn('saved_address', form.errors)

    def test_invalid_phone(self):
        form = OrderCreateForm(order_data(phone='123'), user=self.user)
        self.assertFalse(form.is_valid())
        self.assertIn('phone', form.errors)

    def test_names_are_required(self):
        form = OrderCreateForm(order_data(first_name='', last_name=''), user=self.user)
        self.assertFalse(form.is_valid())
        self.assertIn('first_name', form.errors)
        self.assertIn('last_name', form.errors)


class OrderStatusFormTests(TestCase):
    def test_valid_status(self):
        self.assertTrue(OrderStatusForm({'status': 'confirmed'}).is_valid())

    def test_invalid_status(self):
        form = OrderStatusForm({'status': 'bogus'})
        self.assertFalse(form.is_valid())
        self.assertIn('status', form.errors)


class ReturnRequestFormTests(TestCase):
    def test_valid_reason_is_stripped(self):
        form = ReturnRequestForm({'reason': '   the item is damaged   '})
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data['reason'], 'the item is damaged')

    def test_short_reason_is_rejected(self):
        form = ReturnRequestForm({'reason': 'too short'})   # 9 chars
        self.assertFalse(form.is_valid())
        self.assertIn('reason', form.errors)

    def test_spaces_do_not_count_towards_minimum_length(self):
        form = ReturnRequestForm({'reason': '   123456789   '})
        self.assertFalse(form.is_valid())

    def test_exactly_ten_characters_is_valid(self):
        self.assertTrue(ReturnRequestForm({'reason': '1234567890'}).is_valid())

    def test_reason_is_required(self):
        self.assertFalse(ReturnRequestForm({}).is_valid())


# ----------------------------------------------------------------------
# Services
# ----------------------------------------------------------------------
@mock.patch('orders.services.send_sms_normal_print')
class NotifyOrderStatusChangeTests(SimpleTestCase):
    def order(self, status):
        return Order(phone='09121110000', status=status)

    def test_no_sms_when_status_did_not_change(self, send):
        notify_order_status_change(self.order(Order.Status.CONFIRMED), Order.Status.CONFIRMED)
        send.assert_not_called()

    def test_no_sms_for_status_without_message(self, send):
        notify_order_status_change(self.order(Order.Status.PENDING), Order.Status.CONFIRMED)
        send.assert_not_called()

    def test_sms_for_each_notified_status(self, send):
        for status in (Order.Status.CONFIRMED, Order.Status.PROCESSING, Order.Status.CANCELLED):
            with self.subTest(status=status):
                send.reset_mock()
                notify_order_status_change(self.order(status), Order.Status.PENDING)
                send.assert_called_once()
                phone, text = send.call_args.args
                self.assertEqual(phone, '09121110000')
                self.assertTrue(text)

    def test_messages_are_different_for_each_status(self, send):
        texts = set()
        for status in (Order.Status.CONFIRMED, Order.Status.PROCESSING, Order.Status.CANCELLED):
            send.reset_mock()
            notify_order_status_change(self.order(status), Order.Status.PENDING)
            texts.add(send.call_args.args[1])
        self.assertEqual(len(texts), 3)

    def test_old_status_none_sends_sms(self, send):
        notify_order_status_change(self.order(Order.Status.CONFIRMED), None)
        send.assert_called_once()


# ----------------------------------------------------------------------
# Views: phone verification for guests
# ----------------------------------------------------------------------
class VerifyPhoneViewTests(TestCase):
    def setUp(self):
        self.url = reverse('orders:verify_phone')

    def test_authenticated_user_is_redirected_to_order_create(self):
        self.client.force_login(make_user())
        response = self.client.get(self.url)
        self.assertRedirects(response, reverse('orders:order_create'), fetch_redirect_response=False)

    def test_get_renders_form(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'verify_phone.html')

    def test_invalid_phone_shows_errors(self):
        response = self.client.post(self.url, {'phone': '123'})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['form'].errors)

    def test_registered_phone_is_rejected(self):
        make_user('09125550000')
        response = self.client.post(self.url, {'phone': '09125550000'})
        self.assertRedirects(response, self.url, fetch_redirect_response=False)
        self.assertEqual(message_levels(response), [messages.ERROR])
        self.assertNotIn('verification_code', self.client.session)

    def test_new_phone_stores_code_and_redirects(self):
        response = self.client.post(self.url, {'phone': '09125550000'})
        self.assertRedirects(response, reverse('orders:verify_code'), fetch_redirect_response=False)
        session = self.client.session
        self.assertEqual(session['phone'], '09125550000')
        self.assertEqual(len(session['verification_code']), 6)
        self.assertTrue(session['verification_code'].isdigit())
        self.assertEqual(session['verification_attempts'], 0)
        self.assertEqual(message_levels(response), [messages.SUCCESS])


class VerifyCodeViewTests(TestCase):
    phone = '09125550000'

    def setUp(self):
        self.url = reverse('orders:verify_code')

    def prepare_session(self, code='123456', attempts=0, minutes=1):
        set_session(
            self.client,
            phone=self.phone,
            verification_code=code,
            verification_attempts=attempts,
            verification_expiry=future(minutes),
        )

    def test_get_shows_remaining_seconds(self):
        self.prepare_session()
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'verify_code.html')
        self.assertTrue(0 < response.context['remaining_seconds'] <= 60)

    def test_get_without_session_shows_zero_seconds(self):
        response = self.client.get(self.url)
        self.assertEqual(response.context['remaining_seconds'], 0)

    def test_correct_code_creates_user_logs_in_and_clears_session(self):
        self.prepare_session()
        response = self.client.post(self.url, {'code': '123456'})
        self.assertRedirects(response, reverse('orders:order_create'), fetch_redirect_response=False)
        user = User.objects.get(phone=self.phone)
        self.assertEqual(self.client.session['_auth_user_id'], str(user.pk))
        for key in ('verification_code', 'phone', 'verification_expiry', 'verification_attempts'):
            self.assertNotIn(key, self.client.session)

    def test_wrong_code_increments_attempts(self):
        self.prepare_session()
        response = self.client.post(self.url, {'code': '000000'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.session['verification_attempts'], 1)
        self.assertEqual(User.objects.count(), 0)
        self.assertIn('4', message_texts(response)[0])

    def test_blocked_after_five_attempts(self):
        self.prepare_session(attempts=5)
        response = self.client.post(self.url, {'code': '123456'})
        self.assertRedirects(response, reverse('orders:verify_phone'), fetch_redirect_response=False)
        self.assertEqual(User.objects.count(), 0)
        self.assertNotIn('phone', self.client.session)

    def test_expired_code(self):
        self.prepare_session(minutes=-1)
        response = self.client.post(self.url, {'code': '123456'})
        self.assertRedirects(response, reverse('orders:verify_phone'), fetch_redirect_response=False)
        self.assertEqual(User.objects.count(), 0)
        self.assertEqual(message_levels(response), [messages.ERROR])

    def test_post_without_session_redirects_to_phone_step(self):
        response = self.client.post(self.url, {'code': '123456'})
        self.assertRedirects(response, reverse('orders:verify_phone'), fetch_redirect_response=False)


# ----------------------------------------------------------------------
# Views: order creation
# ----------------------------------------------------------------------
class OrderCreateViewTests(TestCase):
    def setUp(self):
        self.url = reverse('orders:order_create')
        self.user = make_user(first_name='Ali', last_name='Ahmadi')
        self.product = make_product(price=10000, weight=100, inventory=10)
        self.client.force_login(self.user)

    def fill_cart(self, times=2):
        for _ in range(times):
            self.client.post(reverse('cart:add_to_cart', args=[self.product.id]))

    def test_anonymous_user_is_redirected_to_login(self):
        self.client.logout()
        response = self.client.get(self.url)
        self.assertRedirects(response, login_redirect_url(self.url), fetch_redirect_response=False)

    def test_get_prefills_user_info(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'order_create.html')
        initial = response.context['form'].initial
        self.assertEqual(initial['first_name'], 'Ali')
        self.assertEqual(initial['last_name'], 'Ahmadi')
        self.assertEqual(initial['phone'], self.user.phone)

    def test_get_prefills_default_address(self):
        address = Address.objects.create(
            user=self.user, title='Home', province='Fars', city='Shiraz',
            address='Street 5', postal_code='7134567890', is_default=True,
        )
        initial = self.client.get(self.url).context['form'].initial
        self.assertEqual(initial['saved_address'], address.pk)
        self.assertEqual(initial['province'], 'Fars')
        self.assertEqual(initial['postcode'], '7134567890')

    def test_valid_post_creates_order_with_items_and_clears_cart(self):
        self.fill_cart(times=2)
        response = self.client.post(self.url, order_data())
        self.assertRedirects(response, reverse('orders:request'), fetch_redirect_response=False)

        order = Order.objects.get()
        self.assertEqual(order.buyer, self.user)
        self.assertEqual(order.city, 'Tehran')
        self.assertFalse(order.paid)

        item = order.items.get()
        self.assertEqual(item.product, self.product)
        self.assertEqual(item.quantity, 2)
        self.assertEqual(item.price, 10000)
        self.assertEqual(item.weight, 100)

        self.assertEqual(self.client.session['cart'], {})
        self.assertEqual(self.client.session['order_id'], order.id)

    def test_valid_coupon_is_copied_to_order(self):
        self.fill_cart()
        coupon = make_coupon(15)
        set_session(self.client, coupon=coupon.id)
        self.client.post(self.url, order_data())
        order = Order.objects.get()
        self.assertEqual(order.coupon, coupon)
        self.assertEqual(order.discount_percent, 15)
        self.assertNotIn('coupon', self.client.session)

    def test_expired_coupon_is_not_applied(self):
        self.fill_cart()
        now = timezone.now()
        coupon = make_coupon(valid_from=now - datetime.timedelta(days=3),
                             valid_to=now - datetime.timedelta(days=1))
        set_session(self.client, coupon=coupon.id)
        self.client.post(self.url, order_data())
        order = Order.objects.get()
        self.assertIsNone(order.coupon)
        self.assertEqual(order.discount_percent, 0)

    def test_later_coupon_changes_do_not_affect_existing_order(self):
        self.fill_cart()
        coupon = make_coupon(15)
        set_session(self.client, coupon=coupon.id)
        self.client.post(self.url, order_data())
        coupon.discount_percent = 50
        coupon.save()
        self.assertEqual(Order.objects.get().discount_percent, 15)

    def test_saved_address_is_used(self):
        self.fill_cart()
        address = Address.objects.create(
            user=self.user, title='Home', province='Fars', city='Shiraz',
            address='Street 5', postal_code='7134567890',
        )
        self.client.post(self.url, order_data(address='', postcode='', province='', city='',
                                              saved_address=address.pk))
        order = Order.objects.get()
        self.assertEqual((order.province, order.city, order.address, order.postcode),
                         ('Fars', 'Shiraz', 'Street 5', '7134567890'))

    def test_invalid_post_creates_nothing(self):
        self.fill_cart()
        response = self.client.post(self.url, order_data(address='', postcode=''))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['form'].errors)
        self.assertEqual(Order.objects.count(), 0)
        self.assertTrue(self.client.session['cart'])  # سبد دست‌نخورده است


# ----------------------------------------------------------------------
# Views: payment (Zarinpal is always mocked)
# ----------------------------------------------------------------------
AUTHORITY = 'S' + '0' * 35


class SendRequestViewTests(TestCase):
    def setUp(self):
        self.url = reverse('orders:request')
        self.user = make_user()
        self.product = make_product('Phone A', price=10000, weight=100)
        self.order = make_order(self.user)
        add_item(self.order, self.product, quantity=2)
        self.client.force_login(self.user)
        set_session(self.client, order_id=self.order.id)

    @mock.patch('orders.views.requests.post')
    def test_success_redirects_to_gateway_and_saves_authority(self, post):
        post.return_value = fake_response({'data': {'code': 100, 'authority': AUTHORITY}, 'errors': []})
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, views.ZP_API_STARTPAY + AUTHORITY)
        self.order.refresh_from_db()
        self.assertEqual(self.order.authority, AUTHORITY)

    @mock.patch('orders.views.requests.post')
    def test_request_sent_to_gateway_has_correct_data(self, post):
        post.return_value = fake_response({'data': {'code': 100, 'authority': AUTHORITY}, 'errors': []})
        self.client.get(self.url)

        post.assert_called_once()
        self.assertEqual(post.call_args.args[0], views.ZP_API_REQUEST)
        payload = post.call_args.kwargs['json']
        self.assertEqual(payload['merchant_id'], settings.MERCHANT)
        # 20000 (آیتم‌ها) + 20000 (پست)
        self.assertEqual(payload['amount'], 40000)
        self.assertEqual(payload['callback_url'], 'http://testserver' + reverse('orders:verify'))
        self.assertEqual(payload['metadata'], {'mobile': self.user.phone})
        self.assertIn('Phone A', payload['description'])

    @mock.patch('orders.views.requests.post')
    def test_gateway_is_charged_the_discounted_amount(self, post):
        post.return_value = fake_response({'data': {'code': 100, 'authority': AUTHORITY}, 'errors': []})
        self.order.discount_percent = 10
        self.order.save()
        self.client.get(self.url)
        # 20000 - 2000 + 20000
        self.assertEqual(post.call_args.kwargs['json']['amount'], 38000)

    @mock.patch('orders.views.requests.post')
    def test_gateway_error_code_shows_error(self, post):
        post.return_value = fake_response({'data': {'code': -9}, 'errors': {}})
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertIn('Payment error', response.content.decode())
        self.order.refresh_from_db()
        self.assertIsNone(self.order.authority)

    @mock.patch('orders.views.requests.post')
    def test_gateway_error_with_empty_data_list_shows_error(self, post):
        """
        زرین‌پال در خطا معمولاً {"data": [], "errors": {...}} برمی‌گرداند
        (data یک لیست خالی است، نه dict). کد فعلی روی [].get(...) خطا می‌دهد (500).
        راه‌حل: (response_json.get("data") or {}).get("code")
        """
        post.return_value = fake_response(
            {'data': [], 'errors': {'code': -9, 'message': 'Validation error'}}
        )
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertIn('Payment error', response.content.decode())

    @mock.patch('orders.views.requests.post', side_effect=requests.exceptions.Timeout)
    def test_timeout(self, post):
        response = self.client.get(self.url)
        self.assertIn('Timeout Error', response.content.decode())

    @mock.patch('orders.views.requests.post', side_effect=requests.exceptions.ConnectionError)
    def test_connection_error(self, post):
        response = self.client.get(self.url)
        self.assertIn('Connection Error', response.content.decode())

    @mock.patch('orders.views.requests.post')
    def test_invalid_json(self, post):
        bad = mock.Mock()
        bad.status_code = 200
        bad.json.side_effect = ValueError
        post.return_value = bad
        response = self.client.get(self.url)
        self.assertIn('Invalid JSON', response.content.decode())


class VerifyViewTests(TestCase):
    def setUp(self):
        self.url = reverse('orders:verify')
        self.user = make_user()
        self.product = make_product('Phone A', price=10000, weight=100, inventory=10)
        self.order = make_order(self.user, authority='AUTH123')
        add_item(self.order, self.product, quantity=2)   # final cost = 40000
        set_session(self.client, order_id=self.order.id)

    def verify(self, authority='AUTH123', status='OK'):
        params = {}
        if authority is not None:
            params['Authority'] = authority
        if status is not None:
            params['Status'] = status
        return self.client.get(self.url, params)

    def assert_failed(self, response):
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'payment-tracking.html')
        self.assertFalse(response.context['success'])
        self.order.refresh_from_db()
        self.assertFalse(self.order.paid)
        self.product.refresh_from_db()
        self.assertEqual(self.product.inventory, 10)

    @mock.patch('orders.views.requests.post')
    def test_cancelled_payment_does_not_call_gateway(self, post):
        self.assert_failed(self.verify(status='NOK'))
        post.assert_not_called()

    @mock.patch('orders.views.requests.post')
    def test_missing_authority(self, post):
        self.assert_failed(self.verify(authority=None))
        post.assert_not_called()

    @mock.patch('orders.views.requests.post')
    def test_authority_mismatch(self, post):
        self.assert_failed(self.verify(authority='SOMETHING-ELSE'))
        post.assert_not_called()

    @mock.patch('orders.views.requests.post')
    def test_successful_payment(self, post):
        post.return_value = fake_response({'data': {'code': 100, 'ref_id': 987654}})
        response = self.verify()

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'payment-tracking.html')
        self.assertTrue(response.context['success'])
        self.assertEqual(response.context['RefID'], 987654)
        self.assertEqual(response.context['order_id'], self.order.id)

        self.order.refresh_from_db()
        self.assertTrue(self.order.paid)
        self.assertEqual(self.order.status, Order.Status.CONFIRMED)

        transaction_ = Transaction.objects.get()
        self.assertEqual(transaction_.order, self.order)
        self.assertEqual(transaction_.gateway_transaction_id, '987654')
        self.assertEqual(transaction_.price, 40000)

        self.product.refresh_from_db()
        self.assertEqual(self.product.inventory, 8)
        self.assertNotIn('order_id', self.client.session)

    @mock.patch('orders.views.requests.post')
    def test_verify_request_sent_to_gateway(self, post):
        post.return_value = fake_response({'data': {'code': 100, 'ref_id': 1}})
        self.verify()
        self.assertEqual(post.call_args.args[0], views.ZP_API_VERIFY)
        self.assertEqual(post.call_args.kwargs['json'], {
            'merchant_id': settings.MERCHANT,
            'amount': 40000,
            'authority': 'AUTH123',
        })

    @mock.patch('orders.views.requests.post')
    def test_second_callback_does_not_reduce_stock_twice(self, post):
        post.return_value = fake_response({'data': {'code': 100, 'ref_id': 987654}})
        self.verify()
        set_session(self.client, order_id=self.order.id)
        response = self.verify()

        self.assertTrue(response.context['success'])
        self.product.refresh_from_db()
        self.assertEqual(self.product.inventory, 8)
        self.assertEqual(Transaction.objects.count(), 1)

    @mock.patch('orders.views.requests.post')
    def test_code_101_for_already_paid_order_is_success_without_stock_change(self, post):
        Order.objects.filter(pk=self.order.pk).update(paid=True)
        post.return_value = fake_response({'data': {'code': 101, 'ref_id': 555}})
        response = self.verify()
        self.assertTrue(response.context['success'])
        self.product.refresh_from_db()
        self.assertEqual(self.product.inventory, 10)
        self.assertEqual(Transaction.objects.count(), 0)

    @mock.patch('orders.views.requests.post')
    def test_code_101_for_unpaid_order_still_completes_it(self, post):
        post.return_value = fake_response({'data': {'code': 101, 'ref_id': 555}})
        response = self.verify()
        self.assertTrue(response.context['success'])
        self.order.refresh_from_db()
        self.assertTrue(self.order.paid)
        self.product.refresh_from_db()
        self.assertEqual(self.product.inventory, 8)

    @mock.patch('orders.views.requests.post')
    def test_refresh_after_success_does_not_crash_or_double_decrement(self, post):
        post.return_value = fake_response({'data': {'code': 100, 'ref_id': 987654}})
        self.verify()
        self.client.session.flush()
        post.return_value = fake_response({'data': {'code': 101, 'ref_id': 987654}})
        response = self.verify()
        self.assertTrue(response.context['success'])
        self.product.refresh_from_db()
        self.assertEqual(self.product.inventory, 8)
        self.assertEqual(Transaction.objects.count(), 1)

    @mock.patch('orders.views.requests.post')
    def test_gateway_rejects_payment(self, post):
        post.return_value = fake_response({'data': {'code': -50}, 'errors': {}})
        self.assert_failed(self.verify())

    @mock.patch('orders.views.requests.post')
    def test_gateway_rejects_payment_with_empty_data_list(self, post):
        """
        مثل send_request: در پاسخ خطا data معمولاً [] است و کد فعلی روی
        [].get(...) خطا می‌دهد. راه‌حل: (response_json.get("data") or {}).get("code")
        """
        post.return_value = fake_response({'data': [], 'errors': {'code': -50}})
        self.assert_failed(self.verify())

    @mock.patch('orders.views.requests.post')
    def test_missing_ref_id_is_failure(self, post):
        post.return_value = fake_response({'data': {'code': 100}})
        self.assert_failed(self.verify())

    @mock.patch('orders.views.requests.post', side_effect=requests.exceptions.Timeout)
    def test_timeout(self, post):
        response = self.verify()
        self.assertIn('Timeout Error', response.content.decode())
        self.order.refresh_from_db()
        self.assertFalse(self.order.paid)

    @mock.patch('orders.views.requests.post', side_effect=requests.exceptions.ConnectionError)
    def test_connection_error(self, post):
        response = self.verify()
        self.assertIn('Connection Error', response.content.decode())


# ----------------------------------------------------------------------
# Views: order list / detail / status / invoice
# ----------------------------------------------------------------------
class OrdersListViewTests(TestCase):
    def setUp(self):
        self.url = reverse('orders:orders_list')
        self.user = make_user()
        self.other = make_user('09122220000')

    def test_anonymous_user_is_redirected_to_login(self):
        response = self.client.get(self.url)
        self.assertRedirects(response, login_redirect_url(self.url), fetch_redirect_response=False)

    def test_shows_only_own_orders(self):
        mine = make_order(self.user)
        make_order(self.other)
        self.client.force_login(self.user)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'orders_list.html')
        self.assertEqual(list(response.context['orders']), [mine])


class OrderDetailViewTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.other = make_user('09122220000')
        self.order = make_order(self.user)
        self.url = reverse('orders:order_detail', args=[self.order.id])

    def test_anonymous_user_is_redirected_to_login(self):
        response = self.client.get(self.url)
        self.assertRedirects(response, login_redirect_url(self.url), fetch_redirect_response=False)

    def test_owner_can_see_order(self):
        self.client.force_login(self.user)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'order_detail.html')
        self.assertEqual(response.context['order'], self.order)

    def test_other_user_gets_404(self):
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_unknown_order_gets_404(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse('orders:order_detail', args=[99999]))
        self.assertEqual(response.status_code, 404)


class ChangeOrderStatusViewTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.staff = make_user('09123330000', is_staff=True)
        self.order = make_order(self.user)
        self.url = reverse('orders:change_order_status', args=[self.order.id])

    def test_anonymous_user_is_redirected_to_admin_login(self):
        response = self.client.get(self.url)
        self.assertRedirects(
            response, f"{reverse('admin:login')}?next={self.url}",
            fetch_redirect_response=False,
        )

    def test_normal_user_is_redirected_to_admin_login(self):
        self.client.force_login(self.user)
        response = self.client.post(self.url, {'status': 'confirmed'})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith(reverse('admin:login')))
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.PENDING)

    def test_staff_sees_form(self):
        self.client.force_login(self.staff)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'change_order_status.html')

    @mock.patch('orders.views.notify_order_status_change')
    def test_staff_can_change_status_and_customer_is_notified(self, notify):
        self.client.force_login(self.staff)
        response = self.client.post(self.url, {'status': 'confirmed'})
        self.assertRedirects(
            response, reverse('orders:order_detail', args=[self.order.id]),
            fetch_redirect_response=False,
        )
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.CONFIRMED)
        notify.assert_called_once()
        updated_order, old_status = notify.call_args.args
        self.assertEqual(updated_order, self.order)
        self.assertEqual(old_status, 'pending')

    @mock.patch('orders.views.notify_order_status_change')
    def test_invalid_status_changes_nothing(self, notify):
        self.client.force_login(self.staff)
        response = self.client.post(self.url, {'status': 'bogus'})
        self.assertEqual(response.status_code, 200)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.PENDING)
        notify.assert_not_called()

    def test_unknown_order_is_404(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse('orders:change_order_status', args=[99999]))
        self.assertEqual(response.status_code, 404)


FONT_PATH = Path(settings.BASE_DIR) / 'static' / 'fonts' / 'Vazirmatn-Regular.ttf'


class OrderFactorViewTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.other = make_user('09122220000')
        self.order = make_order(self.user, paid=True)
        add_item(self.order, make_product('Phone A', price=10000), quantity=2)
        self.url = reverse('orders:order_factor', args=[self.order.id])

    def test_anonymous_user_is_redirected_to_login(self):
        response = self.client.get(self.url)
        self.assertRedirects(response, login_redirect_url(self.url), fetch_redirect_response=False)

    def test_other_user_gets_404(self):
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(self.url).status_code, 404)

    @skipUnless(FONT_PATH.exists(), 'Vazirmatn font is not available')
    def test_owner_downloads_pdf_invoice(self):
        self.client.force_login(self.user)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertIn('attachment', response['Content-Disposition'])
        self.assertIn(f'invoice-{self.order.id}.pdf', response['Content-Disposition'])
        content = b''.join(response.streaming_content)
        self.assertTrue(content.startswith(b'%PDF'))


# ----------------------------------------------------------------------
# Views: return requests
# ----------------------------------------------------------------------
TEMP_MEDIA_ROOT = tempfile.mkdtemp()


@override_settings(MEDIA_ROOT=TEMP_MEDIA_ROOT)
class ReturnRequestCreateViewTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(TEMP_MEDIA_ROOT, ignore_errors=True)

    def setUp(self):
        self.user = make_user()
        self.other = make_user('09122220000')
        self.order = make_order(self.user, paid=True)
        self.item = add_item(self.order, make_product('Phone A'))
        self.url = reverse('orders:return_request', args=[self.item.id])
        self.detail_url = reverse('orders:order_detail', args=[self.order.id])
        self.client.force_login(self.user)

    def post(self, reason='The phone does not turn on', images=None):
        data = {'reason': reason}
        if images is not None:
            data['images'] = images
        return self.client.post(self.url, data)

    def test_anonymous_user_is_redirected_to_login(self):
        self.client.logout()
        response = self.client.get(self.url)
        self.assertRedirects(response, login_redirect_url(self.url), fetch_redirect_response=False)

    def test_item_of_another_user_is_404(self):
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_get_shows_form(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'return_request.html')
        self.assertEqual(response.context['item'], self.item)

    def test_unpaid_order_cannot_be_returned(self):
        Order.objects.filter(pk=self.order.pk).update(paid=False)
        response = self.post()
        self.assertRedirects(response, self.detail_url, fetch_redirect_response=False)
        self.assertEqual(message_levels(response), [messages.ERROR])
        self.assertEqual(ReturnRequest.objects.count(), 0)

    def test_old_order_cannot_be_returned(self):
        age_order(self.order, 4)
        response = self.post()
        self.assertRedirects(response, self.detail_url, fetch_redirect_response=False)
        self.assertEqual(ReturnRequest.objects.count(), 0)

    def test_pending_or_approved_request_blocks_a_new_one(self):
        for status in (ReturnRequest.Status.PENDING, ReturnRequest.Status.APPROVED):
            with self.subTest(status=status):
                self.client = self.client_class()
                self.client.force_login(self.user)
                ReturnRequest.objects.all().delete()
                make_return_request(self.item, self.user, status)
                response = self.post()
                self.assertRedirects(response, self.detail_url, fetch_redirect_response=False)
                self.assertEqual(message_levels(response), [messages.ERROR])
                self.assertEqual(ReturnRequest.objects.count(), 1)

    def test_rejected_request_does_not_block_a_new_one(self):
        make_return_request(self.item, self.user, ReturnRequest.Status.REJECTED)
        self.assertEqual(self.client.get(self.url).status_code, 200)
        response = self.post()
        self.assertRedirects(response, self.detail_url, fetch_redirect_response=False)
        self.assertEqual(ReturnRequest.objects.count(), 2)

    def test_valid_request_without_images(self):
        response = self.post(reason='   The phone does not turn on   ')
        self.assertRedirects(response, self.detail_url, fetch_redirect_response=False)
        self.assertEqual(message_levels(response), [messages.SUCCESS])
        request = ReturnRequest.objects.get()
        self.assertEqual(request.user, self.user)
        self.assertEqual(request.order_item, self.item)
        self.assertEqual(request.reason, 'The phone does not turn on')
        self.assertEqual(request.status, ReturnRequest.Status.PENDING)
        self.assertEqual(request.return_images.count(), 0)

    def test_valid_request_with_images(self):
        response = self.post(images=[png_file('a.png'), png_file('b.png')])
        self.assertRedirects(response, self.detail_url, fetch_redirect_response=False)
        self.assertEqual(ReturnRequest.objects.get().return_images.count(), 2)

    def test_more_than_five_images_is_rejected(self):
        images = [png_file(f'{i}.png') for i in range(6)]
        response = self.post(images=images)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(message_levels(response), [messages.ERROR])
        self.assertEqual(ReturnRequest.objects.count(), 0)

    def test_exactly_five_images_is_accepted(self):
        images = [png_file(f'{i}.png') for i in range(5)]
        self.post(images=images)
        self.assertEqual(ReturnImage.objects.count(), 5)

    def test_image_bigger_than_two_megabytes_is_rejected(self):
        big = SimpleUploadedFile('big.png', b'0' * (2 * 1024 * 1024 + 1), content_type='image/png')
        response = self.post(images=[big])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(message_levels(response), [messages.ERROR])
        self.assertEqual(ReturnRequest.objects.count(), 0)

    def test_non_image_file_is_rejected(self):
        fake = SimpleUploadedFile('notes.txt', b'hello world', content_type='text/plain')
        response = self.post(images=[fake])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(message_levels(response), [messages.ERROR])
        self.assertEqual(ReturnRequest.objects.count(), 0)

    def test_short_reason_is_rejected(self):
        response = self.post(reason='short')
        self.assertEqual(response.status_code, 200)
        self.assertIn('reason', response.context['form'].errors)
        self.assertEqual(ReturnRequest.objects.count(), 0)


class ValidateReturnImagesTests(SimpleTestCase):
    def test_no_images_is_fine(self):
        self.assertIsNone(views.validate_return_images([]))

    def test_limit_is_five(self):
        self.assertIsNone(views.validate_return_images([png_file() for _ in range(5)]))
        self.assertIsNotNone(views.validate_return_images([png_file() for _ in range(6)]))

    def test_size_limit(self):
        big = SimpleUploadedFile('big.png', b'0' * (views.MAX_IMAGE_SIZE + 1))
        self.assertIsNotNone(views.validate_return_images([big]))

    def test_must_be_a_real_image(self):
        fake = SimpleUploadedFile('fake.png', b'not really an image', content_type='image/png')
        self.assertIsNotNone(views.validate_return_images([fake]))

    def test_valid_image_passes(self):
        self.assertIsNone(views.validate_return_images([png_file()]))


# ----------------------------------------------------------------------
# Views: discount code
# ----------------------------------------------------------------------
class ApplyCodeViewTests(TestCase):
    def setUp(self):
        self.url = reverse('orders:apply_code')
        self.user = make_user()
        self.client.force_login(self.user)

    def test_anonymous_user_is_redirected_to_login(self):
        self.client.logout()
        response = self.client.post(self.url, {'code': 'OFF10'})
        self.assertRedirects(response, login_redirect_url(self.url), fetch_redirect_response=False)

    def test_get_is_not_allowed(self):
        self.assertEqual(self.client.get(self.url).status_code, 405)

    def test_valid_code_is_saved_in_session(self):
        coupon = make_coupon(code='OFF10')
        response = self.client.post(self.url, {'code': 'OFF10'})
        self.assertRedirects(response, reverse('orders:order_create'), fetch_redirect_response=False)
        self.assertEqual(self.client.session['coupon'], coupon.id)
        self.assertEqual(message_levels(response), [messages.SUCCESS])

    def test_spaces_around_code_are_ignored(self):
        coupon = make_coupon(code='OFF10')
        self.client.post(self.url, {'code': '  OFF10  '})
        self.assertEqual(self.client.session['coupon'], coupon.id)

    def test_unknown_code(self):
        response = self.client.post(self.url, {'code': 'NOPE'})
        self.assertRedirects(response, reverse('orders:order_create'), fetch_redirect_response=False)
        self.assertEqual(message_levels(response), [messages.ERROR])
        self.assertNotIn('coupon', self.client.session)

    def test_expired_code(self):
        now = timezone.now()
        make_coupon(code='OLD', valid_from=now - datetime.timedelta(days=3),
                    valid_to=now - datetime.timedelta(days=1))
        response = self.client.post(self.url, {'code': 'OLD'})
        self.assertEqual(message_levels(response), [messages.ERROR])
        self.assertNotIn('coupon', self.client.session)

    def test_inactive_code(self):
        make_coupon(code='OFF', is_active=False)
        response = self.client.post(self.url, {'code': 'OFF'})
        self.assertEqual(message_levels(response), [messages.ERROR])
        self.assertNotIn('coupon', self.client.session)

    def test_empty_code(self):
        response = self.client.post(self.url, {'code': ''})
        self.assertEqual(message_levels(response), [messages.ERROR])


# ----------------------------------------------------------------------
# Admin
# ----------------------------------------------------------------------
class OrderAdminSaveModelTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.model_admin = OrderAdmin(Order, AdminSite())
        self.request = RequestFactory().post('/')

    @mock.patch('orders.admin.notify_order_status_change')
    def test_changing_status_notifies_customer_with_old_status(self, notify):
        order = make_order(self.user)
        order.status = Order.Status.CONFIRMED
        self.model_admin.save_model(self.request, order, None, True)

        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.CONFIRMED)
        notify.assert_called_once_with(order, 'pending')

    @mock.patch('orders.admin.notify_order_status_change')
    def test_creating_order_passes_none_as_old_status(self, notify):
        order = Order(
            buyer=self.user, first_name='A', last_name='B', phone='09121110000',
            address='x', postcode='1234567890', province='p', city='c',
        )
        self.model_admin.save_model(self.request, order, None, False)
        self.assertIsNotNone(order.pk)
        notify.assert_called_once_with(order, None)


class AdminPagesTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(phone='09120000001', password=PASSWORD)
        self.user = make_user()
        self.client.force_login(self.admin)

    def test_changelists_load(self):
        for model in ('order', 'orderitem', 'returnrequest', 'coupon'):
            with self.subTest(model=model):
                response = self.client.get(reverse(f'admin:orders_{model}_changelist'))
                self.assertEqual(response.status_code, 200)

    def test_export_orders_to_excel(self):
        order = make_order(self.user, paid=True)
        response = self.client.post(reverse('admin:orders_order_changelist'), {
            'action': 'export_to_excel',
            '_selected_action': [order.pk],
            'index': 0,
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response['Content-Type'],
            'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        rows = list(openpyxl.load_workbook(io.BytesIO(response.content))['Orders'].values)
        self.assertEqual(rows[0][:3], ('id', 'buyer', 'first_name'))
        self.assertEqual(rows[1][0], order.id)
        self.assertEqual(rows[1][1], self.user.phone)
        self.assertEqual(rows[1][9], True)  # paid


class ReturnRequestAdminTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(phone='09120000001', password=PASSWORD)
        self.user = make_user()
        order = make_order(self.user, paid=True)
        self.item = add_item(order, make_product('Phone A'))
        self.pending = make_return_request(self.item, self.user)
        self.client.force_login(self.admin)

    def run_action(self, action, *requests_):
        return self.client.post(reverse('admin:orders_returnrequest_changelist'), {
            'action': action,
            '_selected_action': [r.pk for r in requests_],
            'index': 0,
        })

    def test_approve_action_approves_pending_requests(self):
        response = self.run_action('approve_requests', self.pending)
        self.assertEqual(response.status_code, 302)
        self.pending.refresh_from_db()
        self.assertEqual(self.pending.status, ReturnRequest.Status.APPROVED)

    def test_reject_action_rejects_pending_requests(self):
        response = self.run_action('reject_requests', self.pending)
        self.assertEqual(response.status_code, 302)
        self.pending.refresh_from_db()
        self.assertEqual(self.pending.status, ReturnRequest.Status.REJECTED)

    def test_actions_do_not_touch_already_reviewed_requests(self):
        done = make_return_request(self.item, self.user, ReturnRequest.Status.REJECTED)
        self.run_action('approve_requests', done)
        done.refresh_from_db()
        self.assertEqual(done.status, ReturnRequest.Status.REJECTED)

    def test_change_page_shows_image_preview(self):
        ReturnImage.objects.create(return_request=self.pending, image='return_images/proof.png')
        response = self.client.get(
            reverse('admin:orders_returnrequest_change', args=[self.pending.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'return_images/proof.png')

    def test_admin_can_change_status_and_note_from_change_form(self):
        url = reverse('admin:orders_returnrequest_change', args=[self.pending.pk])
        response = self.client.post(url, {
            'status': ReturnRequest.Status.REJECTED,
            'admin_note': 'Not eligible',
            'return_images-TOTAL_FORMS': '0',
            'return_images-INITIAL_FORMS': '0',
            'return_images-MIN_NUM_FORMS': '0',
            'return_images-MAX_NUM_FORMS': '1000',
            '_save': 'Save',
        })
        self.assertRedirects(
            response, reverse('admin:orders_returnrequest_changelist'),
            fetch_redirect_response=False,
        )
        self.pending.refresh_from_db()
        self.assertEqual(self.pending.status, ReturnRequest.Status.REJECTED)
        self.assertEqual(self.pending.admin_note, 'Not eligible')


# ----------------------------------------------------------------------
# URLs
# ----------------------------------------------------------------------
class OrdersUrlTests(TestCase):
    def test_reverse_paths(self):
        cases = [
            (('orders:verify_phone', []), '/order/verify-phone/'),
            (('orders:verify_code', []), '/order/verify-code'),
            (('orders:order_create', []), '/order/order-create'),
            (('orders:request', []), '/order/request/'),
            (('orders:verify', []), '/order/verify/'),
            (('orders:orders_list', []), '/order/orders-list/'),
            (('orders:order_detail', [5]), '/order/order-detail/5/'),
            (('orders:change_order_status', [5]), '/order/change-status/5/'),
            (('orders:order_factor', [5]), '/order/order-factor/5/'),
            (('orders:return_request', [5]), '/order/return-request/5/'),
            (('orders:apply_code', []), '/order/apply-code/'),
        ]
        for (name, args), path in cases:
            with self.subTest(name=name):
                self.assertEqual(reverse(name, args=args), path)
                self.assertEqual(resolve(path).view_name, name)
