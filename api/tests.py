import base64
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser, Permission
from django.test import SimpleTestCase, TestCase
from django.urls import resolve, reverse
from django.utils.text import slugify
from rest_framework.test import APITestCase

from orders.models import Order
from shop.models import Category, Product, ProductFeature

from .permissions import IsAdminTehran, IsBuyer
from .serializers import (
    OrderSerializer,
    ProductSerializer,
    ShopUserSerializer,
    UserRegistrationSerializer,
)

User = get_user_model()

PASSWORD = 'Sup3r-Secret-Pass!'


# ----------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------
def make_user(phone='09121110000', **extra):
    extra.setdefault('first_name', 'Ali')
    extra.setdefault('last_name', 'Ahmadi')
    return User.objects.create_user(phone=phone, password=PASSWORD, **extra)


def make_product(name='Phone A', price=10000, off=0, inventory=5):
    category, _ = Category.objects.get_or_create(name='Phones', defaults={'slug': 'phones'})
    product = Product.objects.create(
        category=category, name=name, slug=slugify(name), description='Description',
        inventory=inventory, price=price, off=off,
    )
    Product.objects.filter(pk=product.pk).update(new_price=price - off)
    product.refresh_from_db()
    return product


def make_order(buyer, **extra):
    data = {
        'buyer': buyer, 'first_name': 'Ali', 'last_name': 'Ahmadi',
        'phone': '09121110000', 'address': 'Valiasr St', 'postcode': '1234567890',
        'province': 'Tehran', 'city': 'Tehran',
    }
    data.update(extra)
    return Order.objects.create(**data)


def give_permission(user, codename):
    user.user_permissions.add(Permission.objects.get(codename=codename))


def basic_auth(phone, password):
    token = base64.b64encode(f'{phone}:{password}'.encode()).decode()
    return f'Basic {token}'


# ----------------------------------------------------------------------
# Products
# ----------------------------------------------------------------------
class ProductApiReadTests(APITestCase):
    def setUp(self):
        self.list_url = reverse('api:product-list')
        self.product = make_product('Phone A', price=10000, off=1000)

    def test_anonymous_user_can_list_products(self):
        response = self.client.get(self.list_url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['count'], 1)
        item = response.data['results'][0]
        self.assertEqual(set(item), {'id', 'name', 'description', 'new_price', 'features'})
        self.assertEqual(item['name'], 'Phone A')
        self.assertEqual(item['new_price'], 9000)

    def test_list_is_paginated_by_ten(self):
        for i in range(11):
            make_product(f'Extra {i}')
        response = self.client.get(self.list_url)
        self.assertEqual(response.data['count'], 12)
        self.assertEqual(len(response.data['results']), 10)
        self.assertIsNotNone(response.data['next'])

    def test_detail_includes_features(self):
        ProductFeature.objects.create(product=self.product, name='Color', value='Red')
        response = self.client.get(reverse('api:product-detail', args=[self.product.id]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['features'], [{'name': 'Color', 'value': 'Red'}])

    def test_unknown_product_is_404(self):
        response = self.client.get(reverse('api:product-detail', args=[99999]))
        self.assertEqual(response.status_code, 404)


class ProductDiscountActionTests(APITestCase):
    def setUp(self):
        self.url = reverse('api:product-discount-products')
        make_product('No Discount', price=10000, off=0)
        make_product('Small Discount', price=10000, off=100)
        make_product('Big Discount', price=10000, off=300)

    def names(self, response):
        return sorted(item['name'] for item in response.data)

    def test_default_returns_all_discounted_products(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.names(response), ['Big Discount', 'Small Discount'])

    def test_min_discount_filters_products(self):
        response = self.client.get(self.url, {'min_discount': 100})
        self.assertEqual(self.names(response), ['Big Discount'])

    def test_min_discount_above_all_returns_empty_list(self):
        response = self.client.get(self.url, {'min_discount': 5000})
        self.assertEqual(response.data, [])

    def test_invalid_min_discount_returns_400(self):
        response = self.client.get(self.url, {'min_discount': 'abc'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('error', response.data)


class ProductApiWriteTests(APITestCase):
    def setUp(self):
        self.product = make_product('Phone A')
        self.detail_url = reverse('api:product-detail', args=[self.product.id])
        self.list_url = reverse('api:product-list')
        self.user = make_user()

    def test_anonymous_user_cannot_write(self):
        self.assertEqual(self.client.post(self.list_url, {}, format='json').status_code, 403)
        self.assertEqual(self.client.patch(self.detail_url, {'name': 'X'}, format='json').status_code, 403)
        self.assertEqual(self.client.delete(self.detail_url).status_code, 403)

    def test_user_without_permission_cannot_write(self):
        self.client.force_authenticate(self.user)
        self.assertEqual(self.client.post(self.list_url, {}, format='json').status_code, 403)
        self.assertEqual(self.client.patch(self.detail_url, {'name': 'X'}, format='json').status_code, 403)
        self.assertEqual(self.client.delete(self.detail_url).status_code, 403)
        self.product.refresh_from_db()
        self.assertEqual(self.product.name, 'Phone A')

    def test_user_with_change_permission_can_update(self):
        give_permission(self.user, 'change_product')
        self.client.force_authenticate(self.user)
        response = self.client.patch(self.detail_url, {'name': 'Renamed'}, format='json')
        self.assertEqual(response.status_code, 200)
        self.product.refresh_from_db()
        self.assertEqual(self.product.name, 'Renamed')

    def test_change_permission_does_not_allow_delete(self):
        give_permission(self.user, 'change_product')
        self.client.force_authenticate(self.user)
        self.assertEqual(self.client.delete(self.detail_url).status_code, 403)

    def test_user_with_delete_permission_can_delete(self):
        give_permission(self.user, 'delete_product')
        self.client.force_authenticate(self.user)
        response = self.client.delete(self.detail_url)
        self.assertEqual(response.status_code, 204)
        self.assertFalse(Product.objects.filter(pk=self.product.pk).exists())

    def test_form_encoded_body_is_not_accepted(self):
        """فقط JSON پارسر فعال است."""
        give_permission(self.user, 'change_product')
        self.client.force_authenticate(self.user)
        response = self.client.patch(self.detail_url, {'name': 'X'}, format='multipart')
        self.assertEqual(response.status_code, 415)


# ----------------------------------------------------------------------
# Users
# ----------------------------------------------------------------------
class UserListApiTests(APITestCase):
    def setUp(self):
        self.url = reverse('api:user_list_api')
        self.staff = make_user('09121110001', is_staff=True)
        self.normal = make_user('09121110002')

    def test_anonymous_user_gets_401_with_basic_challenge(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 401)
        self.assertIn('Basic', response['WWW-Authenticate'])

    def test_wrong_password_gets_401(self):
        self.client.credentials(HTTP_AUTHORIZATION=basic_auth(self.staff.phone, 'wrong'))
        self.assertEqual(self.client.get(self.url).status_code, 401)

    def test_non_staff_user_gets_403(self):
        self.client.credentials(HTTP_AUTHORIZATION=basic_auth(self.normal.phone, PASSWORD))
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_staff_user_sees_all_users_without_passwords(self):
        self.client.credentials(HTTP_AUTHORIZATION=basic_auth(self.staff.phone, PASSWORD))
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual({u['phone'] for u in response.data}, {self.staff.phone, self.normal.phone})
        for user in response.data:
            self.assertEqual(set(user), {'id', 'phone', 'first_name', 'last_name',
                                         'is_staff', 'date_joined'})


class UserRegistrationApiTests(APITestCase):
    def setUp(self):
        self.url = reverse('api:register_api')

    def data(self, **override):
        data = {
            'phone': '09125550000',
            'first_name': 'Sara',
            'last_name': 'Karimi',
            'password': PASSWORD,
        }
        data.update(override)
        return data

    def test_anonymous_user_can_register(self):
        response = self.client.post(self.url, self.data(), format='json')
        self.assertEqual(response.status_code, 201)
        user = User.objects.get(phone='09125550000')
        self.assertEqual((user.first_name, user.last_name), ('Sara', 'Karimi'))

    def test_password_is_hashed_and_never_returned(self):
        response = self.client.post(self.url, self.data(), format='json')
        self.assertNotIn('password', response.data)
        user = User.objects.get(phone='09125550000')
        self.assertNotEqual(user.password, PASSWORD)
        self.assertTrue(user.check_password(PASSWORD))

    def test_cannot_register_as_staff(self):
        response = self.client.post(self.url, self.data(is_staff=True), format='json')
        self.assertEqual(response.status_code, 201)
        self.assertFalse(User.objects.get(phone='09125550000').is_staff)

    def test_duplicate_phone_is_rejected(self):
        make_user('09125550000')
        response = self.client.post(self.url, self.data(), format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('phone', response.data)

    def test_required_fields(self):
        response = self.client.post(self.url, {}, format='json')
        self.assertEqual(response.status_code, 400)
        for field in ('phone', 'first_name', 'last_name', 'password'):
            self.assertIn(field, response.data)

    def test_registered_user_can_log_in_with_basic_auth(self):
        self.client.post(self.url, self.data(), format='json')
        self.client.credentials(HTTP_AUTHORIZATION=basic_auth('09125550000', PASSWORD))
        # کاربر عادی است و به لیست کاربران دسترسی ندارد (403 یعنی احراز هویت موفق بوده)
        response = self.client.get(reverse('api:user_list_api'))
        self.assertEqual(response.status_code, 403)


# ----------------------------------------------------------------------
# Orders
# ----------------------------------------------------------------------
class OrderListApiTests(APITestCase):
    def setUp(self):
        self.url = reverse('api:order_list_api')
        self.tehran_admin = User.objects.create_superuser(phone='09141234567', password=PASSWORD)
        self.other_admin = User.objects.create_superuser(phone='09131234567', password=PASSWORD)
        self.tehran_staff = make_user('09145550000', is_staff=True)
        self.normal = make_user('09121110000')
        make_order(self.normal)
        make_order(self.normal)

    def test_anonymous_user_is_denied(self):
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_normal_user_is_denied(self):
        self.client.force_authenticate(self.normal)
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_superuser_with_other_prefix_is_denied(self):
        self.client.force_authenticate(self.other_admin)
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_staff_who_is_not_superuser_is_denied(self):
        self.client.force_authenticate(self.tehran_staff)
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_tehran_superuser_sees_all_orders(self):
        self.client.force_authenticate(self.tehran_admin)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['count'], 2)


class OrderDetailApiTests(APITestCase):
    def setUp(self):
        self.buyer = make_user('09121110000')
        self.other = make_user('09122220000')
        self.order = make_order(self.buyer)
        self.url = reverse('api:order_detail_api', args=[self.order.id])

    def test_buyer_can_see_own_order(self):
        self.client.force_authenticate(self.buyer)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['id'], self.order.id)
        self.assertEqual(response.data['city'], 'Tehran')

    def test_other_user_is_denied(self):
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_anonymous_user_is_denied(self):
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_unknown_order_is_404(self):
        self.client.force_authenticate(self.buyer)
        response = self.client.get(reverse('api:order_detail_api', args=[99999]))
        self.assertEqual(response.status_code, 404)

    def test_write_methods_are_not_allowed(self):
        self.client.force_authenticate(self.buyer)
        self.assertEqual(self.client.delete(self.url).status_code, 405)
        self.assertEqual(self.client.patch(self.url, {}, format='json').status_code, 405)


# ----------------------------------------------------------------------
# Serializers
# ----------------------------------------------------------------------
class SerializerTests(TestCase):
    def test_product_serializer_fields_and_nested_features(self):
        product = make_product('Phone A', price=10000, off=1000)
        ProductFeature.objects.create(product=product, name='Color', value='Red')
        data = ProductSerializer(product).data
        self.assertEqual(list(data), ['id', 'name', 'description', 'new_price', 'features'])
        self.assertEqual(data['features'], [{'name': 'Color', 'value': 'Red'}])

    def test_user_serializer_never_exposes_password(self):
        data = ShopUserSerializer(make_user()).data
        self.assertNotIn('password', data)
        self.assertEqual(set(data), {'id', 'phone', 'first_name', 'last_name',
                                     'is_staff', 'date_joined'})

    def test_registration_serializer_creates_user_with_hashed_password(self):
        serializer = UserRegistrationSerializer(data={
            'phone': '09125550000', 'first_name': 'Sara', 'last_name': 'Karimi',
            'password': PASSWORD,
        })
        self.assertTrue(serializer.is_valid(), serializer.errors)
        user = serializer.save()
        self.assertTrue(user.check_password(PASSWORD))
        self.assertFalse(user.is_staff)

    def test_registration_serializer_password_is_write_only(self):
        serializer = UserRegistrationSerializer(make_user())
        self.assertNotIn('password', serializer.data)

    def test_order_serializer_exposes_all_model_fields(self):
        order = make_order(make_user())
        data = OrderSerializer(order).data
        for field in ('id', 'buyer', 'first_name', 'phone', 'paid', 'status',
                      'discount_percent', 'coupon', 'authority'):
            self.assertIn(field, data)


# ----------------------------------------------------------------------
# Permissions (unit tests)
# ----------------------------------------------------------------------
class PermissionClassTests(TestCase):
    def request_for(self, user):
        return SimpleNamespace(user=user)

    def test_is_admin_tehran(self):
        permission = IsAdminTehran()
        tehran_admin = User.objects.create_superuser(phone='09141234567', password=PASSWORD)
        other_admin = User.objects.create_superuser(phone='09131234567', password=PASSWORD)
        tehran_staff = make_user('09145550000', is_staff=True)

        self.assertTrue(permission.has_permission(self.request_for(tehran_admin), None))
        self.assertFalse(permission.has_permission(self.request_for(other_admin), None))
        self.assertFalse(permission.has_permission(self.request_for(tehran_staff), None))
        self.assertFalse(permission.has_permission(self.request_for(AnonymousUser()), None))

    def test_is_buyer(self):
        permission = IsBuyer()
        buyer = make_user('09121110000')
        other = make_user('09122220000')
        order = make_order(buyer)

        self.assertTrue(permission.has_object_permission(self.request_for(buyer), None, order))
        self.assertFalse(permission.has_object_permission(self.request_for(other), None, order))
        self.assertFalse(permission.has_object_permission(self.request_for(AnonymousUser()), None, order))


# ----------------------------------------------------------------------
# URLs
# ----------------------------------------------------------------------
class ApiUrlTests(SimpleTestCase):
    def test_reverse_paths(self):
        cases = [
            (('api:product-list', []), '/api/products/'),
            (('api:product-detail', [3]), '/api/products/3/'),
            (('api:product-discount-products', []), '/api/products/discount_products/'),
            (('api:user_list_api', []), '/api/users/'),
            (('api:register_api', []), '/api/register/'),
            (('api:order_list_api', []), '/api/orders/'),
            (('api:order_detail_api', [4]), '/api/orders/4/'),
        ]
        for (name, args), path in cases:
            with self.subTest(name=name):
                self.assertEqual(reverse(name, args=args), path)
                self.assertEqual(resolve(path).view_name, name)
