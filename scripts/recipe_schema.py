"""Describe the recipe sections that already appear in a rendered Notes page."""

import json
import re
from urllib.parse import urljoin

from bs4 import NavigableString, Tag


SITE_URL = "https://robot-assisted-projects.github.io/recipe_site/"
INGREDIENTS = {"ingredient", "ingredients", "what you need", "what you'll need"}
INSTRUCTIONS = {"directions", "instructions", "method", "preparation", "steps", "procedure"}
OTHER = {"notes", "tips", "variations", "storage", "serving suggestions", "nutrition", "source"}
METADATA = {"yield": "recipeYield", "servings": "recipeYield", "serves": "recipeYield",
            "prep time": "prepTime", "cook time": "cookTime", "total time": "totalTime"}
LIST_PREFIX = re.compile(r"^(?:[-*•]\s+|\d+[.)]\s+)")
TIME = re.compile(r"(\d+)\s*(hours?|hrs?|minutes?|mins?|seconds?|secs?)\.?", re.I)
INGREDIENT_AMOUNT = re.compile(r"^(?:\d|[¼½¾⅓⅔⅛⅙⅕]|a (?:pinch|dash|handful)\b)", re.I)
STEP_START = re.compile(r"^(?:\d+[.)]\s*)?(?:add|bake|blend|boil|broil|cook|drain|drizzle|fold|grill|heat|mix|pour|preheat|roast|sauté|simmer|stir|toss|whisk)\b", re.I)


def lines(tag):
    parts = []
    for node in tag.descendants:
        if isinstance(node, NavigableString):
            parts.append(str(node))
        elif node.name in {"br", "div", "p", "li"}:
            parts.append("\n")
    return [clean for line in "".join(parts).splitlines() if (clean := " ".join(line.split()))]


def category(label):
    label = label.rstrip(":").strip().casefold()
    if label in INGREDIENTS or label.startswith("ingredients ("):
        return "ingredients"
    if label in INSTRUCTIONS or label.startswith(("how to make", "how to cook")):
        return "instructions"
    if label in OTHER:
        return "other"
    return None


def duration(value):
    units = {"h": "H", "m": "M", "s": "S"}
    matches = list(TIME.finditer(value))
    if not matches or TIME.sub("", value).strip(" ,"):
        return None
    counts = {"H": 0, "M": 0, "S": 0}
    for match in matches:
        counts[units[match[2][0].lower()]] += int(match[1])
    parts = "".join(f"{count}{unit}" for unit, count in counts.items() if count)
    return f"PT{parts or '0S'}"


def ingredient_line(line):
    return (len(line) <= 125 and INGREDIENT_AMOUNT.match(line)
            and not re.match(r"^\d+(?:[.)]\s|\s*°|\s*(?:min(?:ute)?s?|hours?)\b)", line, re.I))


def recipe_details(blocks):
    ingredients, steps, images = [], [], []
    metadata = {}
    section = None
    quantity_lines = sum(bool(ingredient_line(line)) for block in blocks if block.name in {"div", "p"}
                         for line in lines(block))
    for block in blocks:
        for image in block.find_all("img"):
            source = image.get("src", "")
            if source.startswith("../../assets/recipe-photos/"):
                images.append(urljoin(SITE_URL, source.removeprefix("../../")))

        content = lines(block)
        if not content:
            continue
        first, *rest = content
        label, colon, value = first.partition(":")
        match = category(label)
        if match:
            section = match
            content = ([value.strip()] if value.strip() else []) + rest
            if not content:
                continue
        elif colon and label.strip().casefold() in METADATA:
            field = METADATA[label.strip().casefold()]
            val = value.strip() if field == "recipeYield" else duration(value.strip())
            if val:
                metadata[field] = val
            continue

        if section == "other" or block.name in {"h2", "h3", "h4", "hr"}:
            continue
        if block.name in {"ul", "ol"}:
            content = [" ".join(lines(item)) for item in block.find_all("li", recursive=False)]
            if block.name == "ol" and ingredients and not all(ingredient_line(item) for item in content):
                section = "instructions"
            elif block.name == "ul" and not ingredients and any(ingredient_line(item) for item in content):
                if section is None or sum(bool(ingredient_line(item)) for item in content) >= 2:
                    section = "ingredients"
        elif section is None and quantity_lines >= 2 and ingredient_line(first):
            section = "ingredients"
        elif section == "ingredients" and block.name in {"div", "p", "blockquote"}:
            # A prose paragraph after an ingredient list starts the method when no label was given.
            if ingredients and not ingredient_line(first) and (len(first) > 55 or STEP_START.match(first)):
                section = "instructions"
        elif section is None and STEP_START.match(first):
            section = "instructions"

        values = [clean for value in content if (clean := LIST_PREFIX.sub("", value).strip())]
        if section == "ingredients":
            ingredients.extend(values)
        elif section == "instructions":
            steps.extend(values)

    if ingredients:
        metadata["recipeIngredient"] = ingredients
    if steps:
        metadata["recipeInstructions"] = [{"@type": "HowToStep", "text": step} for step in steps]
    if images:
        metadata["image"] = list(dict.fromkeys(images))
    return metadata


def recipe_schemas(body, title, slug):
    blocks = [block for block in body.children if isinstance(block, Tag)]
    groups = [(title, [])]
    for block in blocks:
        if block.name == "h2" and (heading := " ".join(lines(block))) and not category(heading):
            groups.append((heading, []))
        else:
            groups[-1][1].append(block)

    candidates = [(name, recipe_details(items)) for name, items in groups if items]
    complete = [(name, data) for name, data in candidates if data.get("recipeIngredient") and data.get("recipeInstructions")]
    if not complete:
        data = recipe_details(blocks)
        if not (data.get("recipeIngredient") or data.get("recipeInstructions")):
            return []
        complete = [(title, data)]

    page = urljoin(SITE_URL, f"recipes/{slug}/")
    return [
        {"@context": "https://schema.org", "@type": "Recipe", "@id": f"{page}#recipe-{index}",
         "name": name.strip() or "Untitled recipe", "url": page, **data}
        for index, (name, data) in enumerate(complete, start=1)
    ]


def schema_front_matter(schemas):
    # Each object gets its own script element. Escape characters significant in raw HTML.
    if not schemas:
        return ""
    return "recipe_schemas:\n" + "".join(
        "  - |-\n    " + json.dumps(schema, ensure_ascii=False).translate({60: "\\u003c", 62: "\\u003e", 38: "\\u0026"}) + "\n"
        for schema in schemas
    )
