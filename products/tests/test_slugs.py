from django.core.exceptions import ValidationError
from django.test import TestCase

from products.models import Category, Product
from products.slugs import (
    SLUG_MAX_LENGTH, generate_unique_slug, validate_slug_format,
)


class SlugFormatTests(TestCase):

    def test_valid_slugs(self):
        for slug in ("saree", "red-silk-saree", "a1", "3-pcs-set", "x" * 120):
            validate_slug_format(slug)

    def test_invalid_slugs(self):
        for slug in ("", "Red", "a b", "a/b", "a_b", "-a", "a-", "a--b",
                     "a?b=1", "../etc", "সাড়ি", "a.b", " a"):
            with self.assertRaises(ValidationError, msg=repr(slug)):
                validate_slug_format(slug)


class GenerateUniqueSlugTests(TestCase):

    def test_basic_slugify(self):
        self.assertEqual(generate_unique_slug(Category, "Silk Saree"), "silk-saree")
        self.assertEqual(generate_unique_slug(Category, "  Dress 100% Cotton! "), "dress-100-cotton")

    def test_suffix_added_on_collision_and_increments(self):
        Category.objects.create(name="A", slug="silk-saree")
        self.assertEqual(generate_unique_slug(Category, "Silk Saree"), "silk-saree-2")
        Category.objects.create(name="B", slug="silk-saree-2")
        self.assertEqual(generate_unique_slug(Category, "Silk Saree"), "silk-saree-3")

    def test_non_ascii_name_falls_back_to_model_name(self):
        self.assertEqual(generate_unique_slug(Category, "শাড়ি"), "category")
        Category.objects.create(name="x", slug="category")
        self.assertEqual(generate_unique_slug(Category, "শাড়ি"), "category-2")
        self.assertEqual(generate_unique_slug(Product, "!!!"), "product")

    def test_result_always_passes_format_validation(self):
        for name in ("Hello  World", "---", "A/B?C", "ÀÉÎ", "x" * 300, "1 2 3"):
            validate_slug_format(generate_unique_slug(Category, name))

    def test_long_names_are_truncated_and_suffix_still_fits(self):
        long_name = "a" * 300
        first = generate_unique_slug(Category, long_name)
        self.assertEqual(len(first), SLUG_MAX_LENGTH)
        Category.objects.create(name="long", slug=first)
        second = generate_unique_slug(Category, long_name)
        self.assertLessEqual(len(second), SLUG_MAX_LENGTH)
        self.assertNotEqual(first, second)
        self.assertTrue(second.endswith("-2"))