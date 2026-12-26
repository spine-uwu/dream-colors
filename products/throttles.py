from config.throttling import UserScopeThrottle


class ImageUploadThrottle(UserScopeThrottle):
    """Image uploads and re-processing per signed-in user. Each upload costs
    real CPU (decode, crop, re-encode), so it is limited separately."""

    scope = "image_upload"