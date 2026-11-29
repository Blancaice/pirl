# -*- coding: utf-8 -*-
"""Silence the docstring escape warning and drop the now-unused re import."""

import io

path = "pirl/generate.py"
text = io.open(path, encoding="utf-8").read()
old = '''    A proposal's markdown body legitimately contains code fences. The old
    ``re.search(r"```(?:json)?\\s*(.*?)```")`` matched the *first* fence anywhere
    in the text, so a body with an example block truncated the JSON and every
    such proposal was rejected as unparseable.'''
new = '''    A proposal's markdown body legitimately contains code fences. The old code
    searched for the *first* fenced block anywhere in the text, so a body with an
    example block truncated the JSON and such proposals were rejected as
    unparseable.'''
assert text.count(old) == 1
text = text.replace(old, new)
if "re." not in text.replace("re.search", ""):
    text = text.replace("import json\nimport re\n", "import json\n", 1)
io.open(path, "w", encoding="utf-8", newline="").write(text)
print("cleaned generate.py")
