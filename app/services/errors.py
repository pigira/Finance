"""The error every service raises when a business rule refuses a form."""


class FormError(Exception):
    """`field` says where the form shows `message`; "form" means above all fields.
    `private_message`: the same without its quantities, for the Private mode."""

    def __init__(self, field: str, message: str, private_message: str | None = None) -> None:
        super().__init__(message)
        self.field = field
        self.message = message
        self.private_message = private_message or message
