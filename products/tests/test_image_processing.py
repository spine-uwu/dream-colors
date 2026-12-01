
import shutil
import tempfile
from io import BytesIO
from unittest.mock import patch

from PIL import Image

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings

from products.models import Category, Product, ProductImage
from products.image_processing import process_product_image
from products.image_validators import validate_product_image


class ProductImageProcessingTests(TestCase):

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()

        self.settings_override = override_settings(
            MEDIA_ROOT=self.temp_dir
        )
        self.settings_override.enable()

        self.addCleanup(self.settings_override.disable)
        self.addCleanup(
            shutil.rmtree, self.temp_dir, ignore_errors=True
        )

        self.category = Category.objects.create(
            name="Katan",
            slug="katan"
        )

        self.product = Product.objects.create(
            name="Katan Joypuri 3 Pcs",
            slug="katan-joypuri-3-pcs",
            category=self.category,
            price="1500.00"
        )

    def create_uploaded_image(self):
        buffer = BytesIO()

        image = Image.new("RGB", (800, 1000), color="red")
        image.save(buffer, format="JPEG")

        return SimpleUploadedFile(
            "gibberish123.jpg",
            buffer.getvalue(),
            content_type="image/jpeg"
        )

    def test_successful_processing(self):
        uploaded_file = self.create_uploaded_image()
        image_info = validate_product_image(uploaded_file)

        product_image = ProductImage.objects.create(
            product=self.product
        )

        process_product_image(
            product_image,
            uploaded_file,
            image_info
        )

        product_image.refresh_from_db()

        self.assertEqual(
            product_image.processing_status,
            ProductImage.ProcessingStatus.COMPLETED
        )

        self.assertTrue(
            product_image.image.name.endswith(".jpg")
        )

        self.assertTrue(
            product_image.processed_image.name.endswith(".webp")
        )

        self.assertTrue(product_image.image.storage.exists(
            product_image.image.name
        ))

        self.assertTrue(product_image.processed_image.storage.exists(
            product_image.processed_image.name
        ))

    def test_retry_reuses_original(self):
        uploaded_file = self.create_uploaded_image()
        image_info = validate_product_image(uploaded_file)

        product_image = ProductImage.objects.create(
            product=self.product
        )

        process_product_image(
            product_image,
            uploaded_file,
            image_info
        )

        product_image.refresh_from_db()

        original_name = product_image.image.name
        old_processed_name = product_image.processed_image.name

        # Retry without uploading the original again.
        process_product_image(product_image)

        product_image.refresh_from_db()

        self.assertEqual(
            product_image.image.name,
            original_name
        )

        self.assertNotEqual(
            product_image.processed_image.name,
            old_processed_name
        )

        self.assertTrue(
            product_image.image.storage.exists(original_name)
        )

        self.assertFalse(
            product_image.processed_image.storage.exists(
                old_processed_name
            )
        )

    def test_original_survives_processing_failure(self):
        uploaded_file = self.create_uploaded_image()
        image_info = validate_product_image(uploaded_file)

        product_image = ProductImage.objects.create(
            product=self.product
        )

        with patch(
            "products.image_processing.ImageOps.fit",
            side_effect=OSError("Simulated processing failure")
        ):
            with self.assertRaises(OSError):
                process_product_image(
                    product_image,
                    uploaded_file,
                    image_info
                )

        product_image.refresh_from_db()

        self.assertEqual(
            product_image.processing_status,
            ProductImage.ProcessingStatus.FAILED
        )

        self.assertTrue(product_image.image.name)

        self.assertTrue(
            product_image.image.storage.exists(
                product_image.image.name
            )
        )

        self.assertFalse(product_image.processed_image.name)
