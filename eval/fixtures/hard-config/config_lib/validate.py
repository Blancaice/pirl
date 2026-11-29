"""Validation."""


def validate(config: dict):
    errors = []
    if not config.get("host"):
        errors.append("host is required")
    if not isinstance(config.get("port"), int):
        errors.append("port must be an int")
    if not isinstance(config.get("debug"), bool):
        errors.append("debug must be a bool")
    return errors[:1]
