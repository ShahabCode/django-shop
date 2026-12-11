import datetime

from django.contrib.sessions.middleware import SessionMiddleware
from django.test import RequestFactory, TestCase
from django.urls import resolve, reverse
from django.utils import timezone
from django.utils.text import slugify

from orders.models import Coupon
from shop.models import Category, Product

from .cart import Cart
from .context_processors import cart as cart_context_processor


# ----------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------
def make_category(name='Phones'):
    return Category.objects.get_or_create(name=name, defaults={'slug': slugify(name)})[0]


def make_product(name='Phone A', price=10000, off=0, inventory=5, weight=100):
    product = Product.objects.create(
        category=make_category(),
        name=name,
        slug=slugify(name),
        description='Description',
        inventory=inventory,
        price=price,
        off=off,
        weight=weight,
    )
    # برای اینکه تست‌های سبد به signal وابسته نباشند، new_price را صریح می‌گذاریم.
    Product.objects.filter(pk=product.pk).update(new_price=price - off)
    product.refresh_from_db()
    return product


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


def make_request():
    request = RequestFactory().get('/')
    SessionMiddleware(lambda r: None).process_request(request)
    request.session.save()
    return request


def set_session(client, **values):
    session = client.session
    for key, value in values.items():
        session[key] = value
    session.save()


# ----------------------------------------------------------------------
# Cart class
# ----------------------------------------------------------------------
class CartAddTests(TestCase):
    def setUp(self):
        self.request = make_request()
        self.cart = Cart(self.request)

    def test_new_cart_is_empty_and_stored_in_session(self):
        self.assertEqual(len(self.cart), 0)
        self.assertEqual(self.request.session['cart'], {})

    def test_add_new_product_stores_snapshot(self):
        product = make_product(price=10000, off=1000, weight=250)
        self.cart.add(product)
        self.assertEqual(
            self.cart.cart[str(product.id)],
            {'quantity': 1, 'price': 9000, 'weight': 250},
        )

    def test_add_same_product_increments_quantity(self):
        product = make_product(inventory=5)
        self.cart.add(product)
        self.cart.add(product)
        self.assertEqual(self.cart.cart[str(product.id)]['quantity'], 2)

    def test_quantity_never_exceeds_inventory(self):
        product = make_product(inventory=2)
        for _ in range(5):
            self.cart.add(product)
        self.assertEqual(self.cart.cart[str(product.id)]['quantity'], 2)

    def test_add_saves_cart_in_session(self):
        product = make_product()
        self.cart.add(product)
        self.assertIn(str(product.id), self.request.session['cart'])
        self.assertTrue(self.request.session.modified)

    def test_cart_is_restored_from_session(self):
        product = make_product()
        self.cart.add(product)
        again = Cart(self.request)
        self.assertEqual(len(again), 1)


class CartChangeTests(TestCase):
    def setUp(self):
        self.request = make_request()
        self.cart = Cart(self.request)
        self.product = make_product(inventory=10)
        self.key = str(self.product.id)

    def test_decrease_reduces_quantity(self):
        self.cart.add(self.product)
        self.cart.add(self.product)
        self.cart.decrease(self.product)
        self.assertEqual(self.cart.cart[self.key]['quantity'], 1)

    def test_decrease_never_goes_below_one_and_does_not_remove(self):
        self.cart.add(self.product)
        self.cart.decrease(self.product)
        self.assertEqual(self.cart.cart[self.key]['quantity'], 1)

    def test_remove_deletes_item(self):
        self.cart.add(self.product)
        self.cart.remove(self.product)
        self.assertNotIn(self.key, self.cart.cart)
        self.assertNotIn(self.key, self.request.session['cart'])

    def test_remove_missing_item_does_not_fail(self):
        self.cart.remove(self.product)
        self.assertEqual(len(self.cart), 0)

    def test_clear_empties_cart(self):
        self.cart.add(self.product)
        self.cart.clear()
        self.assertEqual(len(self.cart), 0)
        self.assertEqual(self.request.session['cart'], {})


class CartPriceTests(TestCase):
    def setUp(self):
        self.request = make_request()
        self.cart = Cart(self.request)

    def add(self, product, times=1):
        for _ in range(times):
            self.cart.add(product)

    def test_len_is_sum_of_quantities(self):
        self.add(make_product('A', inventory=5), times=2)
        self.add(make_product('B', inventory=5), times=3)
        self.assertEqual(len(self.cart), 5)

    def test_total_price_sums_discounted_prices_times_quantity(self):
        self.add(make_product('A', price=10000, off=1000, inventory=5), times=2)  # 9000 * 2
        self.add(make_product('B', price=5000, inventory=5))                      # 5000
        self.assertEqual(self.cart.get_total_price(), 23000)

    def test_total_price_of_empty_cart_is_zero(self):
        self.assertEqual(self.cart.get_total_price(), 0)

    def test_deleted_products_are_ignored(self):
        keep = make_product('Keep', price=1000)
        gone = make_product('Gone', price=2000)
        self.add(keep)
        self.add(gone)
        gone.delete()
        self.assertEqual(self.cart.get_total_price(), 1000)
        self.assertEqual([item['product'] for item in self.cart], [keep])

    def test_post_price_tiers(self):
        cases = [
            (999, 1, 20000),
            (1000, 1, 30000),
            (1999, 1, 30000),
            (2000, 1, 50000),
            (600, 2, 30000),   # 1200 گرم
            (1000, 3, 50000),  # 3000 گرم
        ]
        for weight, quantity, expected in cases:
            with self.subTest(weight=weight, quantity=quantity):
                cart = Cart(make_request())
                product = make_product(f'P-{weight}-{quantity}', weight=weight, inventory=10)
                for _ in range(quantity):
                    cart.add(product)
                self.assertEqual(cart.get_post_price(), expected)

    def test_iteration_yields_full_item_data(self):
        product = make_product(price=10000, off=1000, weight=300, inventory=5)
        self.add(product, times=2)
        items = list(self.cart)
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item['product'], product)
        self.assertEqual(item['quantity'], 2)
        self.assertEqual(item['price'], 9000)
        self.assertEqual(item['weight'], 300)
        self.assertEqual(item['total'], 18000)


class CartCouponTests(TestCase):
    def setUp(self):
        self.request = make_request()
        self.cart = Cart(self.request)
        self.product = make_product(price=10001, weight=100, inventory=5)
        self.cart.add(self.product)

    def use_coupon(self, coupon_id):
        self.request.session['coupon'] = coupon_id

    def test_no_coupon_in_session(self):
        self.assertIsNone(self.cart.coupon)
        self.assertEqual(self.cart.get_discount(), 0)

    def test_valid_coupon_is_returned(self):
        coupon = make_coupon(10)
        self.use_coupon(coupon.id)
        self.assertEqual(self.cart.coupon, coupon)

    def test_unknown_coupon_id_returns_none(self):
        self.use_coupon(99999)
        self.assertIsNone(self.cart.coupon)

    def test_inactive_coupon_returns_none(self):
        self.use_coupon(make_coupon(is_active=False).id)
        self.assertIsNone(self.cart.coupon)

    def test_expired_coupon_returns_none(self):
        coupon = make_coupon(
            valid_from=timezone.now() - datetime.timedelta(days=3),
            valid_to=timezone.now() - datetime.timedelta(days=1),
        )
        self.use_coupon(coupon.id)
        self.assertIsNone(self.cart.coupon)

    def test_not_started_coupon_returns_none(self):
        coupon = make_coupon(
            valid_from=timezone.now() + datetime.timedelta(days=1),
            valid_to=timezone.now() + datetime.timedelta(days=3),
        )
        self.use_coupon(coupon.id)
        self.assertIsNone(self.cart.coupon)

    def test_discount_is_percentage_of_items_total_rounded_down(self):
        self.use_coupon(make_coupon(10).id)
        # 10001 * 10 // 100 = 1000
        self.assertEqual(self.cart.get_discount(), 1000)

    def test_final_price_is_total_minus_discount_plus_post(self):
        self.use_coupon(make_coupon(10).id)
        # 10001 - 1000 + 20000 (post)
        self.assertEqual(self.cart.get_final_price(), 29001)

    def test_final_price_without_coupon_has_no_discount(self):
        self.assertEqual(self.cart.get_final_price(), 10001 + 20000)

    def test_post_price_is_not_discounted(self):
        self.use_coupon(make_coupon(100).id)
        self.assertEqual(self.cart.get_final_price(), 20000)


# ----------------------------------------------------------------------
# Context processor
# ----------------------------------------------------------------------
class CartContextProcessorTests(TestCase):
    def test_returns_cart_for_request(self):
        request = make_request()
        product = make_product()
        Cart(request).add(product)
        context = cart_context_processor(request)
        self.assertIsInstance(context['cart'], Cart)
        self.assertEqual(len(context['cart']), 1)


# ----------------------------------------------------------------------
# Views
# ----------------------------------------------------------------------
class AddToCartViewTests(TestCase):
    def setUp(self):
        self.product = make_product(price=10000, inventory=3)
        self.url = reverse('cart:add_to_cart', args=[self.product.id])

    def test_get_is_not_allowed(self):
        self.assertEqual(self.client.get(self.url).status_code, 405)

    def test_post_adds_product_and_returns_json(self):
        response = self.client.post(self.url)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['item_count'], 1)
        self.assertEqual(data['total_price'], 10000)
        self.assertIn('html', data)
        self.assertIn(str(self.product.id), self.client.session['cart'])

    def test_second_post_increments_quantity(self):
        self.client.post(self.url)
        data = self.client.post(self.url).json()
        self.assertEqual(data['item_count'], 2)
        self.assertEqual(data['total_price'], 20000)

    def test_quantity_is_limited_by_inventory(self):
        for _ in range(10):
            data = self.client.post(self.url).json()
        self.assertEqual(data['item_count'], 3)

    def test_unknown_product_is_404(self):
        response = self.client.post(reverse('cart:add_to_cart', args=[99999]))
        self.assertEqual(response.status_code, 404)

    def test_each_visitor_has_own_cart(self):
        self.client.post(self.url)
        other_client = self.client_class()
        data = other_client.post(self.url).json()
        self.assertEqual(data['item_count'], 1)


class CartDetailViewTests(TestCase):
    def test_renders_empty_cart(self):
        response = self.client.get(reverse('cart:cart_detail'))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'cart/detail.html')
        self.assertEqual(len(response.context['cart']), 0)

    def test_renders_cart_with_items(self):
        product = make_product()
        self.client.post(reverse('cart:add_to_cart', args=[product.id]))
        response = self.client.get(reverse('cart:cart_detail'))
        self.assertEqual(len(response.context['cart']), 1)


class UpdateQuantityViewTests(TestCase):
    def setUp(self):
        self.product = make_product(price=10000, weight=100, inventory=5)
        self.url = reverse('cart:update_quantity')
        self.client.post(reverse('cart:add_to_cart', args=[self.product.id]))

    def update(self, action, item_id=None):
        return self.client.post(self.url, {
            'item_id': item_id if item_id is not None else self.product.id,
            'action': action,
        })

    def test_get_is_not_allowed(self):
        self.assertEqual(self.client.get(self.url).status_code, 405)

    def test_add_increases_quantity_and_returns_totals(self):
        data = self.update('add').json()
        self.assertTrue(data['success'])
        self.assertEqual(data['quantity'], 2)
        self.assertEqual(data['item_count'], 2)
        self.assertEqual(data['total'], 20000)
        self.assertEqual(data['total_price'], 20000)
        self.assertEqual(data['post_price'], 20000)
        self.assertEqual(data['discount'], 0)
        self.assertEqual(data['final_price'], 40000)

    def test_add_is_limited_by_inventory(self):
        for _ in range(10):
            data = self.update('add').json()
        self.assertEqual(data['quantity'], 5)

    def test_decrease_reduces_quantity(self):
        self.update('add')
        data = self.update('decrease').json()
        self.assertTrue(data['success'])
        self.assertEqual(data['quantity'], 1)

    def test_decrease_stops_at_one(self):
        data = self.update('decrease').json()
        self.assertEqual(data['quantity'], 1)

    def test_unknown_action_changes_nothing(self):
        data = self.update('explode').json()
        self.assertTrue(data['success'])
        self.assertEqual(data['quantity'], 1)

    def test_decrease_for_item_not_in_cart_returns_failure(self):
        other = make_product('Other')
        data = self.update('decrease', item_id=other.id).json()
        self.assertEqual(data, {'success': False, 'error': 'Item not found'})

    def test_add_for_item_not_in_cart_adds_it(self):
        other = make_product('Other', price=5000)
        data = self.update('add', item_id=other.id).json()
        self.assertTrue(data['success'])
        self.assertEqual(data['quantity'], 1)
        self.assertEqual(data['item_count'], 2)

    def test_unknown_product_returns_failure(self):
        data = self.update('add', item_id=99999).json()
        self.assertFalse(data['success'])

    def test_missing_item_id_returns_failure(self):
        response = self.client.post(self.url, {'action': 'add'})
        self.assertFalse(response.json()['success'])

    def test_discount_is_reflected_in_totals(self):
        coupon = make_coupon(10)
        set_session(self.client, coupon=coupon.id)
        data = self.update('add').json()
        # total 20000 ، تخفیف ۱۰٪ = 2000 ، پست 20000
        self.assertEqual(data['discount'], 2000)
        self.assertEqual(data['final_price'], 38000)


class RemoveItemViewTests(TestCase):
    def setUp(self):
        self.first = make_product('First', price=10000, inventory=5)
        self.second = make_product('Second', price=5000, inventory=5)
        self.url = reverse('cart:remove_item')
        self.client.post(reverse('cart:add_to_cart', args=[self.first.id]))
        self.client.post(reverse('cart:add_to_cart', args=[self.second.id]))

    def test_get_is_not_allowed(self):
        self.assertEqual(self.client.get(self.url).status_code, 405)

    def test_removes_item_and_returns_new_totals(self):
        data = self.client.post(self.url, {'item_id': self.first.id}).json()
        self.assertTrue(data['success'])
        self.assertEqual(data['item_count'], 1)
        self.assertEqual(data['total_price'], 5000)
        self.assertEqual(data['post_price'], 20000)
        self.assertEqual(data['final_price'], 25000)
        self.assertEqual(data['discount'], 0)
        self.assertNotIn(str(self.first.id), self.client.session['cart'])

    def test_removing_last_item_gives_empty_cart(self):
        self.client.post(self.url, {'item_id': self.first.id})
        data = self.client.post(self.url, {'item_id': self.second.id}).json()
        self.assertEqual(data['item_count'], 0)
        self.assertEqual(data['total_price'], 0)

    def test_unknown_product_returns_failure(self):
        data = self.client.post(self.url, {'item_id': 99999}).json()
        self.assertEqual(data, {'success': False, 'error': 'Item not found'})

    def test_missing_item_id_returns_failure(self):
        data = self.client.post(self.url, {}).json()
        self.assertFalse(data['success'])


# ----------------------------------------------------------------------
# URLs
# ----------------------------------------------------------------------
class CartUrlTests(TestCase):
    def test_reverse_paths(self):
        cases = [
            (('cart:add_to_cart', [4]), '/cart/add/4/'),
            (('cart:cart_detail', []), '/cart/detail/'),
            (('cart:update_quantity', []), '/cart/update_quantity/'),
            (('cart:remove_item', []), '/cart/remove-item/'),
        ]
        for (name, args), path in cases:
            with self.subTest(name=name):
                self.assertEqual(reverse(name, args=args), path)
                self.assertEqual(resolve(path).view_name, name)
