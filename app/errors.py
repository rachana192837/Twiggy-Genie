"""One error type for every business rule. REST and MCP both render it."""


class TwiggyError(Exception):
    def __init__(self, code: str, message: str, status: int = 400, **details):
        super().__init__(message)
        self.code = code            # stable, machine readable: "ALLERGEN_BLOCKED"
        self.message = message      # readable by a person or a model
        self.status = status        # HTTP status for the REST API
        self.details = details

    def as_dict(self) -> dict:
        return {"error": self.code, "message": self.message, **self.details}
