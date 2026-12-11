import datetime
from types import SimpleNamespace
from unittest import mock

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.test import SimpleTestCase, TestCase
from django.urls import resolve, reverse
from django.db import IntegrityError, transaction
from django.utils import timezone

from .forms import (
    AddressForm,
    ProfileForm,
    ShopUserChangeForm,
    ShopUserCreationForm,
)
from .models import Address
from .otp import clear_otp_session, code_match, generate_code

User = get_user_model()

PASSWORD = 'Sup3r-Secret-Pass!'


# ----------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------
def make_user(phone='09121111111', password=PASSWORD, **extra):
    extra.setdefault('first_name', 'Ali')
    extra.setdefault('last_name', 'Ahmadi')
    return User.objects.create_user(phone=phone, password=password, **extra)


def make_address(user, **extra):
    data = {
        'title': 'Home',
        'province': 'Tehran',
        'city': 'Tehran',
        'address': 'Valiasr St, No. 1',
        'postal_code': '1234567890',
    }
    data.update(extra)
    return Address.objects.create(user=user, **data)


def message_levels(response):
    return [m.level for m in get_messages(response.wsgi_request)]


def message_texts(response):
    return [str(m) for m in get_messages(response.wsgi_request)]


def set_session(client, **values):
    session = client.session
    for key, value in values.items():
        session[key] = value
    session.save()


def login_redirect_url(url_name, *args):
    return f"{reverse('account:login')}?next={reverse(url_name, args=args)}"


# ----------------------------------------------------------------------
# Models
# ----------------------------------------------------------------------
class ShopUserModelTests(TestCase):
    def test_create_user_hashes_password_and_sets_defaults(self):
        user = make_user()
        self.assertEqual(user.phone, '09121111111')
        self.assertNotEqual(user.password, PASSWORD)
        self.assertTrue(user.check_password(PASSWORD))
        self.assertTrue(user.is_active)
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)

    def test_create_user_without_phone_raises(self):
        with self.assertRaises(ValueError):
            User.objects.create_user(phone='', password=PASSWORD)

    def test_create_user_without_password_has_unusable_password(self):
        user = User.objects.create_user(phone='09125550000')
        self.assertFalse(user.has_usable_password())

    def test_create_superuser_sets_flags(self):
        admin = User.objects.create_superuser(phone='09126660000', password=PASSWORD)
        self.assertTrue(admin.is_staff)
        self.assertTrue(admin.is_superuser)

    def test_create_superuser_requires_is_staff(self):
        with self.assertRaises(ValueError):
            User.objects.create_superuser(
                phone='09126660001', password=PASSWORD, is_staff=False
            )

    def test_create_superuser_requires_is_superuser(self):
        with self.assertRaises(ValueError):
            User.objects.create_superuser(
                phone='09126660002', password=PASSWORD, is_superuser=False
            )

    def test_phone_is_unique(self):
        make_user('09127770000')
        with self.assertRaises(IntegrityError), transaction.atomic():
            make_user('09127770000')

    def test_str_and_username_field(self):
        user = make_user()
        self.assertEqual(str(user), '09121111111')
        self.assertEqual(User.USERNAME_FIELD, 'phone')


class AddressModelTests(TestCase):
    def setUp(self):
        self.user = make_user()

    def test_first_address_becomes_default_automatically(self):
        address = make_address(self.user, is_default=False)
        self.assertTrue(address.is_default)

    def test_second_address_is_not_default_by_default(self):
        make_address(self.user)
        second = make_address(self.user, title='Work')
        self.assertFalse(second.is_default)

    def test_new_default_address_unsets_previous_default(self):
        first = make_address(self.user)
        second = make_address(self.user, title='Work', is_default=True)
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertFalse(first.is_default)
        self.assertTrue(second.is_default)

    def test_only_one_default_address_per_user(self):
        make_address(self.user)
        make_address(self.user, title='B', is_default=True)
        make_address(self.user, title='C', is_default=True)
        self.assertEqual(self.user.addresses.filter(is_default=True).count(), 1)

    def test_default_address_of_other_users_is_untouched(self):
        other = make_user('09128880000')
        other_address = make_address(other)
        make_address(self.user)
        make_address(self.user, title='Work', is_default=True)
        other_address.refresh_from_db()
        self.assertTrue(other_address.is_default)

    def test_saving_default_address_again_keeps_it_default(self):
        address = make_address(self.user)
        address.save()
        address.refresh_from_db()
        self.assertTrue(address.is_default)

    def test_str_is_title(self):
        self.assertEqual(str(make_address(self.user, title='Home')), 'Home')

    def test_deleting_user_deletes_addresses(self):
        make_address(self.user)
        self.user.delete()
        self.assertEqual(Address.objects.count(), 0)


# ----------------------------------------------------------------------
# OTP helpers
# ----------------------------------------------------------------------
class OtpHelpersTests(SimpleTestCase):
    def test_generate_code_is_six_digits(self):
        for _ in range(50):
            code = generate_code()
            self.assertEqual(len(code), 6)
            self.assertTrue(code.isdigit())

    def test_code_match_true_for_equal_codes(self):
        self.assertTrue(code_match('123456', '123456'))

    def test_code_match_false_for_different_codes(self):
        self.assertFalse(code_match('123456', '654321'))

    def test_code_match_false_for_empty_or_none(self):
        self.assertFalse(code_match(None, '123456'))
        self.assertFalse(code_match('', '123456'))
        self.assertFalse(code_match('123456', None))
        self.assertFalse(code_match('123456', ''))

    def test_clear_otp_session_removes_only_otp_keys(self):
        request = SimpleNamespace(session={
            'phone': '09121111111',
            'verification_code': '123456',
            'verification_attempts': 2,
            'verification_expiry': 'x',
            'cart': {'1': {}},
        })
        clear_otp_session(request)
        self.assertEqual(request.session, {'cart': {'1': {}}})

    def test_clear_otp_session_works_when_keys_are_missing(self):
        request = SimpleNamespace(session={})
        clear_otp_session(request)
        self.assertEqual(request.session, {})


# ----------------------------------------------------------------------
# Forms
# ----------------------------------------------------------------------
def creation_data(**override):
    data = {
        'phone': '09121234567',
        'first_name': 'Sara',
        'last_name': 'Karimi',
        'password1': PASSWORD,
        'password2': PASSWORD,
    }
    data.update(override)
    return data


class ShopUserCreationFormTests(TestCase):
    def test_valid_form_creates_user_with_hashed_password(self):
        form = ShopUserCreationForm(creation_data())
        self.assertTrue(form.is_valid(), form.errors)
        user = form.save()
        self.assertEqual(user.phone, '09121234567')
        self.assertTrue(user.check_password(PASSWORD))

    def test_invalid_phone_numbers_are_rejected(self):
        bad_phones = [
            'abc12345678',   # not digits
            '0912123456',    # 10 digits
            '091212345678',  # 12 digits
            '08121234567',   # does not start with 09
        ]
        for phone in bad_phones:
            with self.subTest(phone=phone):
                form = ShopUserCreationForm(creation_data(phone=phone))
                self.assertFalse(form.is_valid())
                self.assertIn('phone', form.errors)

    def test_empty_phone_is_rejected_without_crashing(self):
        form = ShopUserCreationForm(creation_data(phone=''))
        self.assertFalse(form.is_valid())
        self.assertIn('phone', form.errors)

    def test_duplicate_phone_is_rejected(self):
        make_user('09121234567')
        form = ShopUserCreationForm(creation_data())
        self.assertFalse(form.is_valid())
        self.assertIn('phone', form.errors)

    def test_password_mismatch_is_rejected(self):
        form = ShopUserCreationForm(creation_data(password2='Different-Pass-123'))
        self.assertFalse(form.is_valid())
        self.assertIn('password2', form.errors)

    def test_names_are_required(self):
        form = ShopUserCreationForm(creation_data(first_name='', last_name=''))
        self.assertFalse(form.is_valid())
        self.assertIn('first_name', form.errors)
        self.assertIn('last_name', form.errors)

    def test_bootstrap_classes_and_phone_attrs(self):
        form = ShopUserCreationForm()
        phone_attrs = form.fields['phone'].widget.attrs
        self.assertIn('form-control', phone_attrs['class'])
        self.assertEqual(phone_attrs['dir'], 'ltr')
        self.assertEqual(phone_attrs['maxlength'], 11)


class ShopUserChangeFormTests(TestCase):
    def setUp(self):
        self.user = make_user('09121234567')

    def _data(self, **override):
        data = {
            'phone': self.user.phone,
            'first_name': 'Ali',
            'last_name': 'Ahmadi',
            'is_active': 'on',
        }
        data.update(override)
        return data

    def test_keeping_own_phone_is_valid(self):
        form = ShopUserChangeForm(self._data(), instance=self.user)
        self.assertTrue(form.is_valid(), form.errors)

    def test_phone_of_another_user_is_rejected(self):
        make_user('09129999999')
        form = ShopUserChangeForm(self._data(phone='09129999999'), instance=self.user)
        self.assertFalse(form.is_valid())
        self.assertIn('phone', form.errors)


class AddressFormTests(TestCase):
    def _data(self, **override):
        data = {
            'title': 'Home',
            'province': 'Tehran',
            'city': 'Tehran',
            'address': 'Valiasr St',
            'postal_code': '1234567890',
        }
        data.update(override)
        return data

    def test_valid_form(self):
        form = AddressForm(self._data())
        self.assertTrue(form.is_valid(), form.errors)

    def test_invalid_postal_codes_are_rejected(self):
        for postal_code in ['123', 'abcdefghij', '12345abcde', '12345678901']:
            with self.subTest(postal_code=postal_code):
                form = AddressForm(self._data(postal_code=postal_code))
                self.assertFalse(form.is_valid())
                self.assertIn('postal_code', form.errors)

    def test_required_fields(self):
        form = AddressForm({})
        self.assertFalse(form.is_valid())
        for field in ('title', 'province', 'city', 'address', 'postal_code'):
            self.assertIn(field, form.errors)
        self.assertNotIn('is_default', form.errors)

    def test_checkbox_gets_bootstrap_check_class(self):
        form = AddressForm()
        self.assertIn('form-check-input', form.fields['is_default'].widget.attrs['class'])


class ProfileFormTests(TestCase):
    def test_saves_names(self):
        user = make_user()
        form = ProfileForm({'first_name': 'Reza', 'last_name': 'Moradi'}, instance=user)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        user.refresh_from_db()
        self.assertEqual((user.first_name, user.last_name), ('Reza', 'Moradi'))

    def test_blank_first_name_is_invalid(self):
        form = ProfileForm({'first_name': '', 'last_name': 'Moradi'}, instance=make_user())
        self.assertFalse(form.is_valid())
        self.assertIn('first_name', form.errors)


# ----------------------------------------------------------------------
# Views
# ----------------------------------------------------------------------
class RegisterViewTests(TestCase):
    def setUp(self):
        self.url = reverse('account:register')

    def test_get_renders_form(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'account/register.html')

    def test_valid_post_creates_user_logs_in_and_redirects(self):
        response = self.client.post(self.url, creation_data())
        self.assertRedirects(response, reverse('shop:products'), fetch_redirect_response=False)
        user = User.objects.get(phone='09121234567')
        self.assertEqual(self.client.session['_auth_user_id'], str(user.pk))

    def test_invalid_post_shows_errors_and_creates_nothing(self):
        response = self.client.post(self.url, creation_data(phone='123'))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['form'].errors)
        self.assertEqual(User.objects.count(), 0)


class LoginViewTests(TestCase):
    def setUp(self):
        self.url = reverse('account:login')
        self.user = make_user('09121234567')

    def test_get_renders_login_page(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'account/login.html')

    def test_valid_credentials_log_the_user_in(self):
        response = self.client.post(self.url, {'phone': '09121234567', 'password': PASSWORD})
        self.assertRedirects(response, reverse('shop:products'), fetch_redirect_response=False)
        self.assertEqual(self.client.session['_auth_user_id'], str(self.user.pk))

    def test_wrong_password_shows_error(self):
        response = self.client.post(self.url, {'phone': '09121234567', 'password': 'wrong'})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['error'])
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_unknown_phone_shows_error(self):
        response = self.client.post(self.url, {'phone': '09120000000', 'password': PASSWORD})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['error'])

    def test_inactive_user_cannot_log_in(self):
        make_user('09123334444', is_active=False)
        response = self.client.post(self.url, {'phone': '09123334444', 'password': PASSWORD})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('_auth_user_id', self.client.session)


class LogoutViewTests(TestCase):
    def test_logout_clears_session_and_redirects(self):
        user = make_user()
        self.client.force_login(user)
        response = self.client.get(reverse('account:logout'))
        self.assertRedirects(response, reverse('shop:products'), fetch_redirect_response=False)
        self.assertNotIn('_auth_user_id', self.client.session)


class AddressListViewTests(TestCase):
    def setUp(self):
        self.url = reverse('account:address_list')
        self.user = make_user()
        self.client.force_login(self.user)

    def _data(self, **override):
        data = {
            'title': 'Home',
            'province': 'Tehran',
            'city': 'Tehran',
            'address': 'Valiasr St',
            'postal_code': '1234567890',
        }
        data.update(override)
        return data

    def test_anonymous_user_is_redirected_to_login(self):
        self.client.logout()
        response = self.client.get(self.url)
        self.assertRedirects(
            response, login_redirect_url('account:address_list'),
            fetch_redirect_response=False,
        )

    def test_lists_only_own_addresses(self):
        mine = make_address(self.user)
        make_address(make_user('09128880000'), title='Other')
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'account/address_list.html')
        self.assertEqual(list(response.context['addresses']), [mine])

    def test_valid_post_creates_address_for_current_user(self):
        response = self.client.post(self.url, self._data())
        self.assertRedirects(response, self.url, fetch_redirect_response=False)
        address = Address.objects.get()
        self.assertEqual(address.user, self.user)
        self.assertTrue(address.is_default)  # first address

    def test_invalid_post_creates_nothing(self):
        response = self.client.post(self.url, self._data(postal_code='12'))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['form'].errors)
        self.assertEqual(Address.objects.count(), 0)


class SetDefaultAddressViewTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.first = make_address(self.user)
        self.second = make_address(self.user, title='Work')
        self.client.force_login(self.user)

    def url(self, address):
        return reverse('account:set_default_address', args=[address.id])

    def test_anonymous_user_is_redirected_to_login(self):
        self.client.logout()
        response = self.client.post(self.url(self.second))
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith(reverse('account:login')))

    def test_get_is_not_allowed(self):
        response = self.client.get(self.url(self.second))
        self.assertEqual(response.status_code, 405)

    def test_post_makes_address_the_default(self):
        response = self.client.post(self.url(self.second))
        self.assertRedirects(response, reverse('account:address_list'), fetch_redirect_response=False)
        self.first.refresh_from_db()
        self.second.refresh_from_db()
        self.assertFalse(self.first.is_default)
        self.assertTrue(self.second.is_default)
        self.assertEqual(message_levels(response), [messages.SUCCESS])

    def test_cannot_change_default_of_another_users_address(self):
        other_address = make_address(make_user('09128880000'))
        response = self.client.post(self.url(other_address))
        self.assertEqual(response.status_code, 404)


class OtpRequestViewTests(TestCase):
    def setUp(self):
        self.url = reverse('account:otp_request')

    def test_authenticated_user_is_redirected(self):
        self.client.force_login(make_user())
        response = self.client.get(self.url)
        self.assertRedirects(response, reverse('shop:products'), fetch_redirect_response=False)

    def test_get_renders_form(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'account/otp_request.html')

    def test_invalid_phone_shows_form_errors(self):
        response = self.client.post(self.url, {'phone': '123'})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['form'].errors)
        self.assertNotIn('phone', self.client.session)

    @mock.patch('account.views.generate_code', return_value='123456')
    def test_valid_phone_stores_code_in_session_and_redirects(self, _generate):
        response = self.client.post(self.url, {'phone': '09121234567'})
        self.assertRedirects(response, reverse('account:otp_verify'), fetch_redirect_response=False)

        session = self.client.session
        self.assertEqual(session['phone'], '09121234567')
        self.assertEqual(session['verification_code'], '123456')
        self.assertEqual(session['verification_attempts'], 0)

        expiry = datetime.datetime.fromisoformat(session['verification_expiry'])
        remaining = (expiry - timezone.now()).total_seconds()
        self.assertTrue(0 < remaining <= 120)


class OtpVerifyViewTests(TestCase):
    phone = '09125550000'

    def setUp(self):
        self.url = reverse('account:otp_verify')

    def prepare_session(self, code='123456', attempts=0, minutes=2, phone=None):
        expiry = timezone.now() + datetime.timedelta(minutes=minutes)
        set_session(
            self.client,
            phone=phone or self.phone,
            verification_code=code,
            verification_attempts=attempts,
            verification_expiry=expiry.isoformat(),
        )

    def test_authenticated_user_is_redirected(self):
        self.client.force_login(make_user())
        response = self.client.get(self.url)
        self.assertRedirects(response, reverse('shop:products'), fetch_redirect_response=False)

    def test_without_phone_in_session_redirects_to_request_page(self):
        response = self.client.get(self.url)
        self.assertRedirects(response, reverse('account:otp_request'), fetch_redirect_response=False)

    def test_get_shows_remaining_seconds(self):
        self.prepare_session()
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'account/otp_verify.html')
        self.assertTrue(0 < response.context['remaining_seconds'] <= 120)

    def test_correct_code_creates_new_user_and_logs_in(self):
        self.prepare_session()
        response = self.client.post(self.url, {'code': '123456'})
        self.assertRedirects(response, reverse('shop:products'), fetch_redirect_response=False)

        user = User.objects.get(phone=self.phone)
        self.assertEqual(self.client.session['_auth_user_id'], str(user.pk))
        self.assertNotIn('phone', self.client.session)
        self.assertNotIn('verification_code', self.client.session)

    def test_correct_code_logs_in_existing_user_without_duplicates(self):
        existing = make_user(self.phone)
        self.prepare_session()
        self.client.post(self.url, {'code': '123456'})
        self.assertEqual(User.objects.filter(phone=self.phone).count(), 1)
        self.assertEqual(self.client.session['_auth_user_id'], str(existing.pk))

    def test_inactive_user_cannot_log_in(self):
        make_user(self.phone, is_active=False)
        self.prepare_session()
        response = self.client.post(self.url, {'code': '123456'})
        self.assertRedirects(response, reverse('account:otp_request'), fetch_redirect_response=False)
        self.assertNotIn('_auth_user_id', self.client.session)
        self.assertEqual(message_levels(response), [messages.ERROR])

    def test_wrong_code_increments_attempts_and_shows_remaining(self):
        self.prepare_session()
        response = self.client.post(self.url, {'code': '000000'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.session['verification_attempts'], 1)
        self.assertNotIn('_auth_user_id', self.client.session)
        texts = message_texts(response)
        self.assertEqual(len(texts), 1)
        self.assertIn('4', texts[0])

    def test_missing_code_counts_as_wrong_attempt(self):
        self.prepare_session()
        response = self.client.post(self.url, {})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.session['verification_attempts'], 1)

    def test_user_is_blocked_after_five_wrong_attempts(self):
        self.prepare_session()
        for _ in range(5):
            response = self.client.post(self.url, {'code': '000000'})
            self.assertEqual(response.status_code, 200)

        # حتی با کد درست هم دیگر قبول نمی‌شود
        response = self.client.post(self.url, {'code': '123456'})
        self.assertRedirects(response, reverse('account:otp_request'), fetch_redirect_response=False)
        self.assertNotIn('_auth_user_id', self.client.session)
        self.assertNotIn('phone', self.client.session)

    def test_expired_code_is_rejected_and_session_cleared(self):
        self.prepare_session(minutes=-1)
        response = self.client.post(self.url, {'code': '123456'})
        self.assertRedirects(response, reverse('account:otp_request'), fetch_redirect_response=False)
        self.assertNotIn('_auth_user_id', self.client.session)
        self.assertNotIn('verification_code', self.client.session)
        self.assertEqual(message_levels(response), [messages.ERROR])

    def test_missing_expiry_is_treated_as_expired(self):
        set_session(self.client, phone=self.phone, verification_code='123456')
        response = self.client.post(self.url, {'code': '123456'})
        self.assertRedirects(response, reverse('account:otp_request'), fetch_redirect_response=False)
        self.assertEqual(User.objects.count(), 0)


class ProfileEditViewTests(TestCase):
    def setUp(self):
        self.url = reverse('account:profile')
        self.user = make_user(first_name='Ali', last_name='Ahmadi')
        self.client.force_login(self.user)

    def test_anonymous_user_is_redirected_to_login(self):
        self.client.logout()
        response = self.client.get(self.url)
        self.assertRedirects(
            response, login_redirect_url('account:profile'),
            fetch_redirect_response=False,
        )

    def test_get_shows_form_with_current_values(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'account/profile.html')
        self.assertEqual(response.context['form'].instance, self.user)

    def test_valid_post_updates_names(self):
        response = self.client.post(self.url, {'first_name': 'Reza', 'last_name': 'Moradi'})
        self.assertRedirects(response, self.url, fetch_redirect_response=False)
        self.user.refresh_from_db()
        self.assertEqual((self.user.first_name, self.user.last_name), ('Reza', 'Moradi'))
        self.assertEqual(message_levels(response), [messages.SUCCESS])

    def test_invalid_post_does_not_change_anything(self):
        response = self.client.post(self.url, {'first_name': '', 'last_name': 'Moradi'})
        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        self.assertEqual(self.user.first_name, 'Ali')

    def test_phone_cannot_be_changed_through_profile(self):
        self.client.post(self.url, {
            'first_name': 'Ali', 'last_name': 'Ahmadi', 'phone': '09120000000',
        })
        self.user.refresh_from_db()
        self.assertEqual(self.user.phone, '09121111111')


# ----------------------------------------------------------------------
# URLs
# ----------------------------------------------------------------------
class AccountUrlTests(SimpleTestCase):
    def test_reverse_paths(self):
        expected = {
            'account:register': '/account/register/',
            'account:login': '/account/login/',
            'account:logout': '/account/logout/',
            'account:address_list': '/account/addresses/',
            'account:otp_request': '/account/otp/',
            'account:otp_verify': '/account/otp/verify/',
            'account:profile': '/account/profile/',
        }
        for name, path in expected.items():
            with self.subTest(name=name):
                self.assertEqual(reverse(name), path)
                self.assertEqual(resolve(path).view_name, name)

    def test_set_default_address_url(self):
        url = reverse('account:set_default_address', args=[7])
        self.assertEqual(url, '/account/addresses/7/default/')
        self.assertEqual(resolve(url).view_name, 'account:set_default_address')
