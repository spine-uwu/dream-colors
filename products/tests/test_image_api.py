import shutil
import tempfile
from io import BytesIO

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from PIL import Image
from rest_framework.test import APIClient

from orders.tests.helpers import auth_client, make_admin, make_product, make_user
from products.models import ProductImage


def make_file(name="a.jpg", fmt="JPEG", size=(800, 1000), color="red"):
    buffer = BytesIO()
    Image.new("RGB", size, color=color).save(buffer, format=fmt)
    content_type = {"JPEG": "image/jpeg", "PNG": "image/png", "GIF": "image/gif"}[fmt]
    return SimpleUploadedFile(name, buffer.getvalue(), content_type=content_type)


class ImageApiBase(TestCase):

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        override = override_settings(MEDIA_ROOT=self.temp_dir)
        override.enable()
        self.addCleanup(override.disable)
        self.addCleanup(shutil.rmtree, self.temp_dir, ignore_errors=True)

        self.admin = auth_client(make_admin())
        self.customer = auth_client(make_user())
        self.anon = APIClient()
        self.product = make_product()
        self.upload_url = f"/api/products/{self.product.pk}/images/"
        self.bulk_url = f"/api/products/{self.product.pk}/images/bulk/"

    def upload(self, client=None, primary=False, **file_kwargs):
        return (client or self.admin).post(
            self.upload_url,
            {"image": make_file(**file_kwargs), "is_primary": "true" if primary else "false"},
            format="multipart",
        )

    def uploaded(self, primary=False, **file_kwargs):
        response = self.upload(primary=primary, **file_kwargs)
        self.assertEqual(response.status_code, 201, response.content)
        return ProductImage.objects.get(pk=response.json()["ProductImageId"])

    def failed_image(self):
        """An image whose original exists but whose processing failed."""
        image = ProductImage.objects.create(
            product=self.product,
            processing_status=ProductImage.ProcessingStatus.FAILED,
            processing_error="boom",
        )
        buffer = BytesIO()
        Image.new("RGB", (600, 800), "blue").save(buffer, format="JPEG")
        image.image.save("orig.jpg", ContentFile(buffer.getvalue()), save=True)
        return image


class ImagePermissionTests(ImageApiBase):

    def test_all_image_endpoints_are_admin_only(self):
        image = self.uploaded()
        calls = [
            ("post", self.upload_url, {"image": make_file(), "is_primary": "false"}),
            ("post", self.bulk_url, {"images": [make_file()]}),
            ("post", f"/api/images/{image.pk}/retry/", {}),
            ("patch", f"/api/images/{image.pk}/primary/", {}),
            ("delete", f"/api/images/{image.pk}/", None),
        ]
        for client, expected in ((self.anon, 401), (self.customer, 403)):
            for method, url, body in calls:
                kwargs = {"format": "multipart"} if body and "image" in str(body.keys()) else {"format": "json"}
                response = (getattr(client, method)(url, body, **kwargs) if body is not None
                            else getattr(client, method)(url))
                self.assertEqual(response.status_code, expected, (method, url))
        self.assertEqual(ProductImage.objects.count(), 1)  # nothing added or removed


class ImageUploadTests(ImageApiBase):

    def test_upload_processes_to_900x1200_webp(self):
        image = self.uploaded(primary=True)
        self.assertEqual(image.processing_status, "COMPLETED")
        self.assertTrue(image.is_primary)
        self.assertTrue(default_storage.exists(image.image.name))
        with default_storage.open(image.processed_image.name, "rb") as handle:
            processed = Image.open(handle)
            self.assertEqual((processed.format, processed.size), ("WEBP", (900, 1200)))

    def test_png_is_accepted(self):
        self.assertEqual(self.upload(name="a.png", fmt="PNG").status_code, 201)

    def test_invalid_uploads_are_400_and_leave_no_record(self):
        bad_files = [
            SimpleUploadedFile("fake.jpg", b"not an image", content_type="image/jpeg"),
            make_file("anim.gif", fmt="GIF"),
            SimpleUploadedFile("empty.jpg", b"", content_type="image/jpeg"),
        ]
        for bad in bad_files:
            response = self.admin.post(self.upload_url, {"image": bad, "is_primary": "false"}, format="multipart")
            self.assertEqual(response.status_code, 400, bad.name)
        self.assertEqual(ProductImage.objects.count(), 0)

    def test_missing_image_is_400(self):
        self.assertEqual(self.admin.post(self.upload_url, {}, format="multipart").status_code, 400)

    def test_unknown_product_is_404(self):
        response = self.admin.post("/api/products/999999/images/", {"image": make_file()}, format="multipart")
        self.assertEqual(response.status_code, 404)

    def test_second_primary_upload_is_rejected(self):
        first = self.uploaded(primary=True)
        response = self.upload(primary=True)
        self.assertEqual(response.status_code, 400)
        self.assertIn("is_primary", response.json())
        first.refresh_from_db()
        self.assertTrue(first.is_primary)
        self.assertEqual(ProductImage.objects.count(), 1)


class BulkUploadTests(ImageApiBase):

    def test_mixed_batch_reports_each_file(self):
        response = self.admin.post(self.bulk_url, {"images": [
            make_file("one.jpg"),
            SimpleUploadedFile("bad.jpg", b"junk", content_type="image/jpeg"),
            make_file("two.png", fmt="PNG"),
        ]}, format="multipart")
        self.assertEqual(response.status_code, 207)
        data = response.json()
        self.assertEqual((data["total"], data["successful"], data["failed"]), (3, 2, 1))
        by_name = {r["filename"]: r for r in data["results"]}
        self.assertTrue(by_name["one.jpg"]["success"])
        self.assertFalse(by_name["bad.jpg"]["success"])
        self.assertTrue(by_name["two.png"]["success"])
        self.assertEqual(ProductImage.objects.count(), 2)

    def test_empty_batch_is_400(self):
        self.assertEqual(self.admin.post(self.bulk_url, {}, format="multipart").status_code, 400)

    def test_bulk_never_sets_primary(self):
        self.admin.post(self.bulk_url, {"images": [make_file()]}, format="multipart")
        self.assertFalse(ProductImage.objects.get().is_primary)


class RetryTests(ImageApiBase):

    def test_failed_image_can_be_retried(self):
        image = self.failed_image()
        response = self.admin.post(f"/api/images/{image.pk}/retry/")
        self.assertEqual(response.status_code, 200, response.content)
        image.refresh_from_db()
        self.assertEqual(image.processing_status, "COMPLETED")
        self.assertTrue(default_storage.exists(image.processed_image.name))

    def test_only_failed_images_can_be_retried(self):
        image = self.uploaded()
        self.assertEqual(self.admin.post(f"/api/images/{image.pk}/retry/").status_code, 400)

    def test_retry_unknown_is_404(self):
        self.assertEqual(self.admin.post("/api/images/999999/retry/").status_code, 404)


class SetPrimaryTests(ImageApiBase):

    def test_set_primary_swaps(self):
        first = self.uploaded(primary=True)
        second = self.uploaded()
        response = self.admin.patch(f"/api/images/{second.pk}/primary/")
        self.assertEqual(response.status_code, 200)
        first.refresh_from_db(); second.refresh_from_db()
        self.assertFalse(first.is_primary)
        self.assertTrue(second.is_primary)
        self.assertEqual(ProductImage.objects.filter(product=self.product, is_primary=True).count(), 1)

    def test_failed_image_cannot_become_primary(self):
        image = self.failed_image()
        self.assertEqual(self.admin.patch(f"/api/images/{image.pk}/primary/").status_code, 400)
        image.refresh_from_db()
        self.assertFalse(image.is_primary)

    def test_unknown_image_is_404(self):
        self.assertEqual(self.admin.patch("/api/images/999999/primary/").status_code, 404)


class DeleteImageTests(ImageApiBase):

    def delete(self, image):
        with self.captureOnCommitCallbacks(execute=True):
            return self.admin.delete(f"/api/images/{image.pk}/")

    def test_delete_removes_record_and_both_files(self):
        image = self.uploaded()
        original, processed = image.image.name, image.processed_image.name
        self.assertTrue(default_storage.exists(original) and default_storage.exists(processed))
        self.assertEqual(self.delete(image).status_code, 204)
        self.assertFalse(ProductImage.objects.filter(pk=image.pk).exists())
        self.assertFalse(default_storage.exists(original))
        self.assertFalse(default_storage.exists(processed))

    def test_deleting_non_primary_keeps_primary(self):
        primary = self.uploaded(primary=True)
        other = self.uploaded()
        self.delete(other)
        primary.refresh_from_db()
        self.assertTrue(primary.is_primary)

    def test_deleting_primary_promotes_oldest_completed_image(self):
        primary = self.uploaded(primary=True)
        failed = self.failed_image()
        oldest = self.uploaded()
        newest = self.uploaded()
        self.delete(primary)
        for image in (failed, oldest, newest):
            image.refresh_from_db()
        self.assertTrue(oldest.is_primary)
        self.assertFalse(newest.is_primary)
        self.assertFalse(failed.is_primary)

    def test_deleting_only_primary_leaves_product_without_primary(self):
        primary = self.uploaded(primary=True)
        self.assertEqual(self.delete(primary).status_code, 204)
        self.assertFalse(ProductImage.objects.filter(product=self.product).exists())

    def test_delete_failed_image_without_processed_file(self):
        image = self.failed_image()
        self.assertEqual(self.delete(image).status_code, 204)

    def test_delete_unknown_is_404_and_deleting_twice_is_404(self):
        self.assertEqual(self.admin.delete("/api/images/999999/").status_code, 404)
        image = self.uploaded()
        self.delete(image)
        self.assertEqual(self.delete(image).status_code, 404)

    def test_other_products_images_are_untouched(self):
        other_product = make_product()
        other = ProductImage.objects.create(product=other_product, is_primary=True)
        image = self.uploaded(primary=True)
        self.delete(image)
        other.refresh_from_db()
        self.assertTrue(other.is_primary)


class PublicImageVisibilityTests(ImageApiBase):

    def test_public_detail_shows_only_completed_images_primary_first(self):
        self.uploaded()
        self.failed_image()
        primary = self.uploaded(primary=True)
        data = APIClient().get(f"/api/products/{self.product.pk}/").json()
        self.assertEqual(len(data["images"]), 2)
        self.assertTrue(data["images"][0]["is_primary"])
        self.assertEqual(data["images"][0]["ProductImageId"], primary.pk)
        self.assertTrue(data["images"][0]["image_url"].endswith(".webp"))
        self.assertNotIn("original", str(data).lower())

    def test_public_list_shows_primary_image_url_only_when_completed(self):
        self.uploaded(primary=True)
        item = APIClient().get("/api/products/").json()["results"][0]
        self.assertTrue(item["primary_image"].endswith(".webp"))