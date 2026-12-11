import datetime
import html
from importlib import import_module
from urllib.parse import parse_qs

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.template import Context, Template
from django.template.backends.django import get_installed_libraries
from django.test import RequestFactory, SimpleTestCase, TestCase
from django.urls import resolve, reverse
from django.utils import timezone
from django.utils.text import slugify

from .context_processors import nav_categories
from .models import (
    Category,
    FavoriteProduct,
    Image,
    Product,
    ProductFeature,
)
from .views import PRODUCTS_PER_PAGE

User = get_user_model()


# ----------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------
def make_user(phone='09121111111', **extra):
    extra.setdefault('first_name', 'Ali')
    extra.setdefault('last_name', 'Ahmadi')
    return User.objects.create_user(phone=phone, password='Sup3r-Secret-Pass!', **extra)


def make_category(name='Phones'):
    return Category.objects.create(name=name, slug=slugify(name))


def make_product(category, name='Phone A', price=1000, off=0, inventory=5, weight=100, **extra):
    product = Product.objects.create(
        category=category,
        name=name,
        slug=slugify(name),
        description='Description',
        inventory=inventory,
        price=price,
        off=off,
        weight=weight,
        **extra,
    )
    # برای اینکه بقیه‌ی تست‌ها به signal وابسته نباشند، new_price را صریح می‌گذاریم.
    Product.objects.filter(pk=product.pk).update(new_price=price - off)
    product.refresh_from_db()
    return product


def set_age(product, days):
    """محصول را «days» روز قدیمی‌تر می‌کند (برای تست مرتب‌سازی)."""
    Product.objects.filter(pk=product.pk).update(
        created=timezone.now() - datetime.timedelta(days=days)
    )


def names(page_or_list):
    return [product.name for product in page_or_list]


def shop_library_name():
    """اسم فایل templatetags ما را نمی‌دانیم؛ خودمان پیدایش می‌کنیم."""
    for name, path in get_installed_libraries().items():
        if path.startswith('shop.'):
            library = import_module(path).register
            if 'fa_num' in library.filters and 'url_replace' in library.tags:
                return name
    raise AssertionError('shop templatetag library with fa_num/url_replace not found')


def render_template(template_string, **context):
    source = '{% load ' + shop_library_name() + ' %}' + template_string
    return Template(source).render(Context(context)).strip()


# ----------------------------------------------------------------------
# Models
# ----------------------------------------------------------------------
class CategoryModelTests(TestCase):
    def test_str_and_absolute_url(self):
        category = make_category('Phones')
        self.assertEqual(str(category), 'Phones')
        self.assertEqual(category.get_absolute_url(), '/products/phones/')

    def test_categories_are_ordered_by_name(self):
        make_category('Zebra')
        make_category('Apple')
        self.assertEqual([c.name for c in Category.objects.all()], ['Apple', 'Zebra'])

    def test_slug_is_unique(self):
        make_category('Phones')
        with self.assertRaises(IntegrityError), transaction.atomic():
            Category.objects.create(name='Other', slug='phones')


class ProductModelTests(TestCase):
    def setUp(self):
        self.category = make_category()

    def test_str_and_absolute_url(self):
        product = make_product(self.category, 'Phone A')
        self.assertEqual(str(product), 'Phone A')
        self.assertEqual(product.get_absolute_url(), f'/products/{product.id}/phone-a/')

    def test_discount_percent(self):
        cases = [
            (1000, 250, 25),
            (3, 1, 33),     # round(33.33)
            (1000, 0, 0),   # بدون تخفیف
            (0, 0, 0),      # قیمت صفر
        ]
        for price, off, expected in cases:
            with self.subTest(price=price, off=off):
                product = Product(price=price, off=off)
                self.assertEqual(product.discount_percent, expected)

    def test_signal_sets_new_price_on_create(self):
        product = Product.objects.create(
            category=self.category, name='X', slug='x', description='d',
            price=1000, off=300,
        )
        self.assertEqual(product.new_price, 700)

    def test_signal_recalculates_new_price_on_update(self):
        product = Product.objects.create(
            category=self.category, name='X', slug='x', description='d',
            price=1000, off=300,
        )
        product.off = 500
        product.save()
        product.refresh_from_db()
        self.assertEqual(product.new_price, 500)

    def test_clean_rejects_discount_bigger_than_price(self):
        """
        این تست باید با ValidationError خودِ Django کار کند.
        اگر در shop/models.py ValidationError را از rest_framework.exceptions
        import کرده باشی، این تست fail می‌شود (و ادمین هم موقع این خطا 500 می‌دهد).
        """
        product = Product(price=100, off=200)
        with self.assertRaises(ValidationError):
            product.clean()

    def test_clean_accepts_discount_equal_or_lower_than_price(self):
        Product(price=200, off=200).clean()
        Product(price=200, off=0).clean()

    def test_products_are_ordered_newest_first(self):
        old = make_product(self.category, 'Old')
        new = make_product(self.category, 'New')
        set_age(old, 5)
        set_age(new, 1)
        self.assertEqual(names(Product.objects.all()), ['New', 'Old'])

    def test_slug_is_unique(self):
        make_product(self.category, 'Phone A')
        with self.assertRaises(IntegrityError), transaction.atomic():
            Product.objects.create(
                category=self.category, name='Another', slug='phone-a',
                description='d', price=1,
            )

    def test_deleting_category_deletes_its_products(self):
        make_product(self.category)
        self.category.delete()
        self.assertEqual(Product.objects.count(), 0)


class ProductRelatedModelsTests(TestCase):
    def setUp(self):
        self.category = make_category()
        self.product = make_product(self.category)

    def test_feature_str(self):
        feature = ProductFeature.objects.create(product=self.product, name='Color', value='Red')
        self.assertEqual(str(feature), 'Color:Red')

    def test_image_can_be_created_without_file(self):
        image = Image.objects.create(product=self.product, title='Front')
        self.assertEqual(self.product.images.get(), image)

    def test_related_names(self):
        ProductFeature.objects.create(product=self.product, name='Color', value='Red')
        self.assertEqual(self.product.features.count(), 1)
        self.assertEqual(self.category.products.count(), 1)


class FavoriteProductModelTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.product = make_product(make_category())

    def test_str(self):
        favorite = FavoriteProduct.objects.create(user=self.user, product=self.product)
        self.assertEqual(str(favorite), f'{self.user} - {self.product.name}')

    def test_same_product_cannot_be_favorited_twice_by_same_user(self):
        FavoriteProduct.objects.create(user=self.user, product=self.product)
        with self.assertRaises(IntegrityError), transaction.atomic():
            FavoriteProduct.objects.create(user=self.user, product=self.product)

    def test_two_users_can_favorite_the_same_product(self):
        FavoriteProduct.objects.create(user=self.user, product=self.product)
        FavoriteProduct.objects.create(user=make_user('09122222222'), product=self.product)
        self.assertEqual(FavoriteProduct.objects.count(), 2)

    def test_favorites_are_deleted_with_product(self):
        FavoriteProduct.objects.create(user=self.user, product=self.product)
        self.product.delete()
        self.assertEqual(FavoriteProduct.objects.count(), 0)

    def test_favorites_are_deleted_with_user(self):
        FavoriteProduct.objects.create(user=self.user, product=self.product)
        self.user.delete()
        self.assertEqual(FavoriteProduct.objects.count(), 0)


# ----------------------------------------------------------------------
# Context processor and template tags
# ----------------------------------------------------------------------
class NavCategoriesContextProcessorTests(TestCase):
    def test_returns_all_categories(self):
        make_category('Phones')
        make_category('Laptops')
        request = RequestFactory().get('/')
        result = nav_categories(request)
        self.assertEqual([c.name for c in result['nav_categories']], ['Laptops', 'Phones'])

    def test_empty_when_there_are_no_categories(self):
        result = nav_categories(RequestFactory().get('/'))
        self.assertEqual(list(result['nav_categories']), [])


class FaNumFilterTests(SimpleTestCase):
    def test_converts_digits_and_adds_thousand_separator(self):
        cases = [
            (12000, '۱۲٬۰۰۰'),
            (1234567, '۱٬۲۳۴٬۵۶۷'),
            (999, '۹۹۹'),
            (0, '۰'),
            ('1500', '۱٬۵۰۰'),
        ]
        for value, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(render_template('{{ value|fa_num }}', value=value), expected)

    def test_non_numeric_values_are_returned_unchanged(self):
        self.assertEqual(render_template('{{ value|fa_num }}', value='abc'), 'abc')
        self.assertEqual(render_template('{{ value|fa_num }}', value=None), 'None')


class UrlReplaceTagTests(SimpleTestCase):
    def render(self, query, tag):
        request = RequestFactory().get('/products/', query)
        output = render_template(tag, request=request)
        return request, parse_qs(html.unescape(output))

    def test_replaces_only_the_given_parameter(self):
        _, params = self.render(
            {'q': 'shoe', 'sort': 'cheapest', 'page': '2'}, '{% url_replace page=3 %}'
        )
        self.assertEqual(params, {'q': ['shoe'], 'sort': ['cheapest'], 'page': ['3']})

    def test_adds_missing_parameter(self):
        _, params = self.render({'q': 'shoe'}, '{% url_replace page=2 %}')
        self.assertEqual(params, {'q': ['shoe'], 'page': ['2']})

    def test_does_not_modify_the_original_request(self):
        request, _ = self.render({'page': '2'}, '{% url_replace page=5 %}')
        self.assertEqual(request.GET['page'], '2')


# ----------------------------------------------------------------------
# Views: product list
# ----------------------------------------------------------------------
class ProductListViewTests(TestCase):
    def setUp(self):
        self.url = reverse('shop:products')
        self.phones = make_category('Phones')
        self.laptops = make_category('Laptops')

        self.cheap = make_product(self.phones, 'Cheap Phone', price=1000, inventory=3)
        self.mid = make_product(self.phones, 'Mid Phone', price=5000, off=1000, inventory=0)
        self.pricey = make_product(self.laptops, 'Pricey Laptop', price=20000, inventory=2)
        set_age(self.cheap, 3)
        set_age(self.mid, 2)
        set_age(self.pricey, 1)

    def get_names(self, **params):
        response = self.client.get(self.url, params)
        self.assertEqual(response.status_code, 200)
        return names(response.context['products'])

    def test_renders_full_page_template(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'shop/list.html')

    def test_vary_header_contains_x_requested_with(self):
        response = self.client.get(self.url)
        self.assertIn('X-Requested-With', response['Vary'])

    def test_ajax_request_renders_only_the_partial(self):
        response = self.client.get(self.url, headers={'X-Requested-With': 'XMLHttpRequest'})
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'shop/_product_results.html')
        self.assertTemplateNotUsed(response, 'shop/list.html')

    def test_default_sort_is_newest_first(self):
        self.assertEqual(self.get_names(), ['Pricey Laptop', 'Mid Phone', 'Cheap Phone'])

    def test_sort_cheapest(self):
        # قیمت‌ها بر اساس new_price: Cheap=1000, Mid=4000, Pricey=20000
        self.assertEqual(
            self.get_names(sort='cheapest'),
            ['Cheap Phone', 'Mid Phone', 'Pricey Laptop'],
        )

    def test_sort_expensive(self):
        self.assertEqual(
            self.get_names(sort='expensive'),
            ['Pricey Laptop', 'Mid Phone', 'Cheap Phone'],
        )

    def test_unknown_sort_falls_back_to_newest(self):
        response = self.client.get(self.url, {'sort': 'nonsense'})
        self.assertEqual(response.context['sort'], 'newest')
        self.assertEqual(
            names(response.context['products']),
            ['Pricey Laptop', 'Mid Phone', 'Cheap Phone'],
        )

    def test_search_is_case_insensitive_and_stripped(self):
        self.assertEqual(self.get_names(q='  PHONE '), ['Mid Phone', 'Cheap Phone'])

    def test_search_without_results(self):
        self.assertEqual(self.get_names(q='nothing-here'), [])

    def test_in_stock_filter(self):
        self.assertEqual(self.get_names(in_stock='1'), ['Pricey Laptop', 'Cheap Phone'])

    def test_in_stock_other_values_do_not_filter(self):
        self.assertEqual(len(self.get_names(in_stock='0')), 3)

    def test_min_price_uses_discounted_price(self):
        self.assertEqual(self.get_names(min_price='4000', sort='cheapest'),
                         ['Mid Phone', 'Pricey Laptop'])

    def test_max_price_uses_discounted_price(self):
        self.assertEqual(self.get_names(max_price='4000', sort='cheapest'),
                         ['Cheap Phone', 'Mid Phone'])

    def test_price_range(self):
        self.assertEqual(self.get_names(min_price='2000', max_price='10000'), ['Mid Phone'])

    def test_non_numeric_prices_are_ignored(self):
        self.assertEqual(len(self.get_names(min_price='abc', max_price='-5')), 3)

    def test_filters_work_together(self):
        self.assertEqual(self.get_names(q='phone', in_stock='1'), ['Cheap Phone'])

    def test_category_page_shows_only_its_products(self):
        url = reverse('shop:product_list_by_category', args=[self.laptops.slug])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['category'], self.laptops)
        self.assertEqual(names(response.context['products']), ['Pricey Laptop'])

    def test_unknown_category_is_404(self):
        response = self.client.get(reverse('shop:product_list_by_category', args=['nope']))
        self.assertEqual(response.status_code, 404)

    def test_filters_are_kept_in_context(self):
        response = self.client.get(self.url, {'q': 'phone', 'in_stock': '1',
                                              'min_price': '10', 'max_price': '99999'})
        context = response.context
        self.assertEqual(context['q'], 'phone')
        self.assertEqual(context['in_stock'], '1')
        self.assertEqual(context['min_price'], '10')
        self.assertEqual(context['max_price'], '99999')

    def test_anonymous_user_has_no_favorite_ids(self):
        response = self.client.get(self.url)
        self.assertEqual(response.context['favorite_ids'], set())

    def test_favorite_ids_of_logged_in_user(self):
        user = make_user()
        FavoriteProduct.objects.create(user=user, product=self.cheap)
        FavoriteProduct.objects.create(user=make_user('09122222222'), product=self.mid)
        self.client.force_login(user)
        response = self.client.get(self.url)
        self.assertEqual(response.context['favorite_ids'], {self.cheap.id})


class ProductListPaginationTests(TestCase):
    def setUp(self):
        self.url = reverse('shop:products')
        category = make_category()
        for i in range(PRODUCTS_PER_PAGE + 1):
            product = make_product(category, f'Product {i:02d}')
            set_age(product, i)  # Product 00 جدیدترین است

    def test_first_page_is_full(self):
        response = self.client.get(self.url)
        self.assertEqual(len(response.context['products']), PRODUCTS_PER_PAGE)
        self.assertTrue(response.context['products'].has_next())

    def test_second_page_has_the_rest(self):
        response = self.client.get(self.url, {'page': 2})
        self.assertEqual(names(response.context['products']), [f'Product {PRODUCTS_PER_PAGE:02d}'])

    def test_out_of_range_page_returns_last_page(self):
        response = self.client.get(self.url, {'page': 999})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['products'].number, 2)

    def test_invalid_page_returns_first_page(self):
        response = self.client.get(self.url, {'page': 'abc'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['products'].number, 1)


# ----------------------------------------------------------------------
# Views: product detail
# ----------------------------------------------------------------------
class ProductDetailViewTests(TestCase):
    def setUp(self):
        self.phones = make_category('Phones')
        self.laptops = make_category('Laptops')
        self.product = make_product(self.phones, 'Phone A')

    def url(self, product=None, **override):
        product = product or self.product
        return reverse('shop:product_detail', args=[
            override.get('id', product.id),
            override.get('slug', product.slug),
        ])

    def test_renders_product(self):
        response = self.client.get(self.url())
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'shop/detail.html')
        self.assertEqual(response.context['product'], self.product)

    def test_wrong_slug_is_404(self):
        self.assertEqual(self.client.get(self.url(slug='wrong-slug')).status_code, 404)

    def test_wrong_id_is_404(self):
        self.assertEqual(self.client.get(self.url(id=99999)).status_code, 404)

    def test_related_products_are_same_category_without_itself(self):
        sibling = make_product(self.phones, 'Phone B')
        make_product(self.laptops, 'Laptop A')
        response = self.client.get(self.url())
        related = list(response.context['related_products'])
        self.assertEqual(related, [sibling])

    def test_related_products_are_limited_to_four(self):
        for i in range(6):
            make_product(self.phones, f'Sibling {i}')
        response = self.client.get(self.url())
        self.assertEqual(len(response.context['related_products']), 4)

    def test_favorite_ids_for_logged_in_user(self):
        user = make_user()
        FavoriteProduct.objects.create(user=user, product=self.product)
        self.client.force_login(user)
        response = self.client.get(self.url())
        self.assertEqual(response.context['favorite_ids'], {self.product.id})

    def test_anonymous_user_has_empty_favorite_ids(self):
        response = self.client.get(self.url())
        self.assertEqual(response.context['favorite_ids'], set())


# ----------------------------------------------------------------------
# Views: favorites
# ----------------------------------------------------------------------
class ToggleFavoriteViewTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.product = make_product(make_category())
        self.url = reverse('shop:toggle_favorite', args=[self.product.id])

    def test_get_is_not_allowed(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(self.url).status_code, 405)

    def test_anonymous_user_gets_401_with_login_url(self):
        response = self.client.post(self.url)
        self.assertEqual(response.status_code, 401)
        data = response.json()
        self.assertFalse(data['success'])
        self.assertEqual(data['error'], 'login_required')
        self.assertEqual(data['login_url'], reverse('account:login'))
        self.assertEqual(FavoriteProduct.objects.count(), 0)

    def test_first_post_adds_favorite(self):
        self.client.force_login(self.user)
        response = self.client.post(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'success': True, 'is_favorite': True, 'count': 1})
        self.assertTrue(FavoriteProduct.objects.filter(user=self.user, product=self.product).exists())

    def test_second_post_removes_favorite(self):
        self.client.force_login(self.user)
        self.client.post(self.url)
        response = self.client.post(self.url)
        self.assertEqual(response.json(), {'success': True, 'is_favorite': False, 'count': 0})
        self.assertEqual(FavoriteProduct.objects.count(), 0)

    def test_count_is_per_user(self):
        other_product = make_product(make_category('Laptops'), 'Laptop A')
        FavoriteProduct.objects.create(user=make_user('09122222222'), product=other_product)
        self.client.force_login(self.user)
        response = self.client.post(self.url)
        self.assertEqual(response.json()['count'], 1)

    def test_unknown_product_is_404(self):
        self.client.force_login(self.user)
        response = self.client.post(reverse('shop:toggle_favorite', args=[99999]))
        self.assertEqual(response.status_code, 404)


class FavoriteListViewTests(TestCase):
    def setUp(self):
        self.url = reverse('shop:favorite_list')
        self.user = make_user()
        category = make_category()
        self.first = make_product(category, 'First')
        self.second = make_product(category, 'Second')

    def test_anonymous_user_is_redirected_to_login(self):
        response = self.client.get(self.url)
        self.assertRedirects(
            response, f"{reverse('account:login')}?next={self.url}",
            fetch_redirect_response=False,
        )

    def test_shows_only_own_favorites_newest_first(self):
        old = FavoriteProduct.objects.create(user=self.user, product=self.first)
        new = FavoriteProduct.objects.create(user=self.user, product=self.second)
        FavoriteProduct.objects.filter(pk=old.pk).update(created=timezone.now() - datetime.timedelta(days=1))
        FavoriteProduct.objects.filter(pk=new.pk).update(created=timezone.now())
        FavoriteProduct.objects.create(user=make_user('09122222222'), product=self.first)

        self.client.force_login(self.user)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'shop/favorite_list.html')
        favorites = list(response.context['favorites'])
        self.assertEqual([f.product.name for f in favorites], ['Second', 'First'])

    def test_empty_list(self):
        self.client.force_login(self.user)
        response = self.client.get(self.url)
        self.assertEqual(list(response.context['favorites']), [])


# ----------------------------------------------------------------------
# URLs
# ----------------------------------------------------------------------
class ShopUrlTests(TestCase):
    def test_reverse_paths(self):
        cases = [
            (('shop:products', []), '/products/'),
            (('shop:product_list_by_category', ['phones']), '/products/phones/'),
            (('shop:product_detail', [3, 'phone-a']), '/products/3/phone-a/'),
            (('shop:toggle_favorite', [3]), '/favorites/toggle/3/'),
            (('shop:favorite_list', []), '/favorites/'),
        ]
        for (name, args), path in cases:
            with self.subTest(name=name):
                self.assertEqual(reverse(name, args=args), path)
                self.assertEqual(resolve(path).view_name, name)

    def test_home_redirects_to_products(self):
        response = self.client.get('/')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse('shop:products'))
