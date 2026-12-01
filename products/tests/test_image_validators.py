from io import BytesIO

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from rest_framework.exceptions import ValidationError
from PIL import Image

from products.image_validators import (
    validate_product_image,
    MAX_FILE_SIZE,
)


class ProductImageValidatorTests(SimpleTestCase):

    def create_image(self, image_format, filename=None):
        buffer = BytesIO()

        image = Image.new("RGB", (800, 1000), color="red")
        image.save(buffer, format=image_format)

        extension = {
            "JPEG": ".jpg",
            "PNG": ".png",
            "WEBP": ".webp",
        }[image_format]

        return SimpleUploadedFile(
            filename or f"test{extension}",
            buffer.getvalue(),
            content_type="application/octet-stream"
        )

    def test_valid_image_formats(self):
        for image_format in ["JPEG", "PNG", "WEBP"]:
            with self.subTest(image_format=image_format):
                uploaded_file = self.create_image(image_format)

                result = validate_product_image(uploaded_file)

                self.assertEqual(result["format"], image_format)
                self.assertEqual(result["width"], 800)
                self.assertEqual(result["height"], 1000)

    def test_fake_file_extension(self):
        # Actual content is PNG, but filename says JPEG.
        uploaded_file = self.create_image(
            "PNG",
            filename="fake.jpg"
        )

        result = validate_product_image(uploaded_file)

        self.assertEqual(result["format"], "PNG")
        self.assertEqual(result["extension"], ".png")

    def test_corrupted_image(self):
        uploaded_file = SimpleUploadedFile(
            "corrupted.jpg",
            b"This is not an image"
        )

        with self.assertRaises(ValidationError):
            validate_product_image(uploaded_file)

    def test_oversized_file(self):
        uploaded_file = SimpleUploadedFile(
            "large.jpg",
            b"fake content"
        )

        # Simulate an oversized upload without allocating 25 MB.
        uploaded_file.size = MAX_FILE_SIZE + 1

        with self.assertRaises(ValidationError):
            validate_product_image(uploaded_file)