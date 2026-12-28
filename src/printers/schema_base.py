from pydantic import BaseModel, ConfigDict


class BaseSchema(BaseModel):
    """Printers API schemas: attribute docstrings are published to OpenAPI, unknown fields are ignored."""

    model_config = ConfigDict(use_attribute_docstrings=True)
