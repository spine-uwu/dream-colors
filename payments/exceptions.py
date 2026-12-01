class PaymentsUnavailable(Exception):
    """Online payments are switched off or not configured."""


class PaymentGatewayError(Exception):
    """The gateway refused or could not be reached; the attempt failed."""