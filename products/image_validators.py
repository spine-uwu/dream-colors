import warnings

from PIL import Image, UnidentifiedImageError
from rest_framework.exceptions import ValidationError


MAX_FILE_SIZE = 25 * 1024 * 1024  # 25 MB
MAX_IMAGE_PIXELS = 40_000_000     # 40 megapixels
MAX_IMAGE_DIMENSION = 12_000

ALLOWED_FORMATS = {
    "JPEG": ".jpg",
    "PNG": ".png",
    "WEBP": ".webp",
}


def validate_product_image(uploaded_file):
    """
    Validate an uploaded product image.

    Returns:
        dict: Actual image format, dimensions and extension.
    """

    # 1. Check file size
    if uploaded_file.size > MAX_FILE_SIZE:
        raise ValidationError(
            "Image cannot exceed 25 MB."
        )

    try:
        # Treat Pillow's decompression bomb warning as an error.
        with warnings.catch_warnings():
            warnings.simplefilter(
                "error",
                Image.DecompressionBombWarning
            )

            # 2. Identify the actual image format.
            with Image.open(uploaded_file) as image:
                image_format = image.format
                width, height = image.size
                frame_count = getattr(image, "n_frames", 1)

                # 3. Check supported formats.
                if image_format not in ALLOWED_FORMATS:
                    raise ValidationError(
                        "Only JPEG, PNG and WebP images are allowed."
                    )

                # 4. Reject animated images.
                if frame_count > 1:
                    raise ValidationError(
                        "Animated images are not supported."
                    )

                # 5. Check dimensions.
                if width <= 0 or height <= 0:
                    raise ValidationError(
                        "Invalid image dimensions."
                    )

                if width > MAX_IMAGE_DIMENSION or height > MAX_IMAGE_DIMENSION:
                    raise ValidationError(
                        "Image dimensions cannot exceed 12000 pixels."
                    )

                if width * height > MAX_IMAGE_PIXELS:
                    raise ValidationError(
                        "Image exceeds the maximum allowed pixel count."
                    )

                # 6. Verify image structure.
                image.verify()

            # 7. Reopen and fully decode the image.
            uploaded_file.seek(0)

            with Image.open(uploaded_file) as image:
                image.load()

    except ValidationError:
        raise

    except (
        UnidentifiedImageError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
        OSError,
        ValueError,
    ) as exc:
        raise ValidationError(
            "The uploaded file is corrupted or is not a valid image."
        ) from exc

    finally:
        # Make the upload readable again for subsequent operations.
        uploaded_file.seek(0)

    return {
        "format": image_format,
        "width": width,
        "height": height,
        "extension": ALLOWED_FORMATS[image_format],
    }