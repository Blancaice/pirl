"""Configuration loading."""


def load_config(raw):
    return {"host": raw.get("HOST"), "port": raw.get("PORT")}
