from unittest import mock

from products.models import ProductImage

from .test_image_api import ImageApiBase, make_file


class BulkUploadLimitTests(ImageApiBase):

    def post(self, count):
        return self.admin.post(
            self.bulk_url,
            {"images": [make_file(f"img{i}.jpg") for i in range(count)]},
            format="multipart",
        )

    def test_too_many_files_are_rejected_before_any_processing(self):
        with mock.patch("products.views.MAX_BULK_IMAGES", 2):
            response = self.post(3)
        self.assertEqual(response.status_code, 400)
        self.assertIn("at most 2", response.json()["detail"])
        self.assertEqual(ProductImage.objects.count(), 0)

    def test_exactly_the_limit_is_accepted(self):
        with mock.patch("products.views.MAX_BULK_IMAGES", 2):
            response = self.post(2)
        self.assertEqual(response.status_code, 207)
        self.assertEqual(response.json()["successful"], 2)

    def test_the_default_limit_is_twenty(self):
        from products.views import MAX_BULK_IMAGES
        self.assertEqual(MAX_BULK_IMAGES, 20)