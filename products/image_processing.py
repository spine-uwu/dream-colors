import logging
from io import BytesIO

from django.core.files.base import ContentFile
from django.utils.text import slugify

from PIL import Image, ImageOps

STORE_NAME = "dream-colors"

OUTPUT_WIDTH = 900
OUTPUT_HEIGHT = 1200
WEBP_QUALITY = 85

logger = logging.getLogger(__name__)

def process_product_image(product_image, uploaded_file=None, image_info=None):

    product = product_image.product
    image_id = product_image.pk

    base_name = (
        f"{slugify(STORE_NAME)}-"
        f"{slugify(product.slug)}-"
        f"{image_id}"
    )

    storage = product_image.image.storage

    original_filename = (
        f"{base_name}{image_info['extension']}"
        if image_info
        else None
    )

    processed_filename = f"{base_name}.webp"

    original_path = (
        f"products/originals/{original_filename}"
        if original_filename
        else None
    )

    processed_path = f"products/processed/{processed_filename}"

    old_original_name = product_image.image.name
    old_processed_name = product_image.processed_image.name

    product_image.processing_status = (
        product_image.ProcessingStatus.PROCESSING
    )
    product_image.processing_error = ""
    product_image.save(
        update_fields=["processing_status", "processing_error"]
    )

    new_original_name = None
    new_processed_name = None

    try:
        # Reuse the existing original during retries.
        if old_original_name and storage.exists(old_original_name):
            with storage.open(old_original_name, "rb") as original_file:
                original_content = original_file.read()

        else:
            if uploaded_file is None or image_info is None:
                raise ValueError("Original image is unavailable.")

            uploaded_file.seek(0)
            original_content = uploaded_file.read()
            uploaded_file.seek(0)

            # Save the original image.
            new_original_name = storage.save(
                original_path,
                ContentFile(original_content)
            )

            product_image.image.name = new_original_name
            product_image.save(update_fields=["image"])

        # Generate the WebP image.
        with Image.open(BytesIO(original_content)) as image:
            image = ImageOps.exif_transpose(image)

            processed = ImageOps.fit(
                image,
                (OUTPUT_WIDTH, OUTPUT_HEIGHT),
                method=Image.Resampling.LANCZOS,
                centering=(0.5, 0.5)
            )

            # Normalize image mode for WebP compatibility.
            if processed.mode not in ("RGB", "RGBA"):
                processed = processed.convert("RGB")

            output = BytesIO()

            processed.save(
                output,
                format="WEBP",
                quality=WEBP_QUALITY,
                method=6
            )

        # Save the new processed image without deleting the old one.
        new_processed_name = storage.save(
            processed_path,
            ContentFile(output.getvalue())
        )

        # Update the database before removing the previous file.
        product_image.processed_image.name = new_processed_name
        product_image.processing_status = (
            product_image.ProcessingStatus.COMPLETED
        )
        product_image.processing_error = ""

        product_image.save(
            update_fields=[
                "processed_image",
                "processing_status",
                "processing_error",
            ]
        )

        # Delete the previous processed image only after successful update.
        if (
            old_processed_name
            and old_processed_name != new_processed_name
            and storage.exists(old_processed_name)
        ):
            storage.delete(old_processed_name)

        return product_image

    except Exception:
        logger.exception(
            "Failed to process ProductImage ID %s",
            image_id
        )

        # Clean up newly created files if the operation failed.
        if new_processed_name and storage.exists(new_processed_name):
            storage.delete(new_processed_name)

        product_image.processing_status = (
            product_image.ProcessingStatus.FAILED
        )
        product_image.processing_error = (
            "Image processing failed. Please retry."
        )

        product_image.save(
            update_fields=[
                "processing_status",
                "processing_error",
            ]
        )

        raise
