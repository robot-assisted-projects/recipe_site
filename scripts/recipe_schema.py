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
RECOVERY_STEPS = {"assembly", "cooking", "prep", "process"}
COPIED_STEP = re.compile(r"^(?:step\s+\d+|\(?\d+[.)])(?:[.):]\s*|\s+|$)", re.I)
NESTED_BLOCKS = {"h2", "h3", "h4", "div", "p", "ul", "ol", "blockquote", "hr", "table"}
REFERENCE = re.compile(r"^(?:https?://|via\b|(?:have|need|want) to transcribe\b|for more (?:variations|details)\b)", re.I)
COPIED_BULLET = re.compile(r"^[-*•]\s+")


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


def recovery_category(label):
    label = re.sub(r"^\s*#{1,6}\s*|\s+#{1,6}\s*$", "", label).strip(" :").casefold()
    return "instructions" if label in RECOVERY_STEPS else category(label)


def recovery_blocks(body):
    """Look through Notes wrappers that contain only nested blocks."""
    for block in body.children:
        if not isinstance(block, Tag):
            continue
        children = [child for child in block.children if not (isinstance(child, NavigableString) and not child.strip())]
        names = {getattr(child, "name", None) for child in children}
        wrapper = block.name in {"div", "section", "article"} and names & NESTED_BLOCKS and names <= NESTED_BLOCKS | {"br"}
        lists = block.name in {"ul", "ol"} and names and names <= {"ul", "ol", "br"}
        if wrapper or lists:
            yield from recovery_blocks(block)
        else:
            yield block


def merge_section_fragments(blocks):
    """Recombine a section label split across adjacent Apple Notes heading fragments."""
    index = 0
    while index < len(blocks):
        block = blocks[index]
        if block.name in {"h2", "h3", "h4"} and not recovery_category(" ".join(lines(block))):
            parts = []
            for end in range(index, min(index + 7, len(blocks))):
                fragment = blocks[end]
                if fragment.name != block.name:
                    break
                text = " ".join(lines(fragment))
                if not text or len(text) > 25 or recovery_category(text):
                    break
                parts.append(text)
                role = recovery_category("".join(parts)) or recovery_category(" ".join(parts))
                if end > index and role in {"ingredients", "instructions"}:
                    block = Tag(name="h3")
                    block.string = role
                    index = end
                    break
        yield block
        index += 1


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


def recipe_details(blocks, *, recover=False):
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
        match = recovery_category(label) if recover else category(label)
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

        marker = None
        if recover:
            content = [line for line in content if not REFERENCE.match(line) and not re.fullmatch(r"[\\#*\- ]+", line)]
            if not content:
                continue
            first = content[0]
            marker = COPIED_STEP.match(first)
            if marker and (first.casefold().startswith("step ") or section == "instructions" or ingredients):
                section = "instructions"
                content = [part for part in [first[marker.end():].strip(), *content[1:]] if part]
                if not content:
                    continue
                first = content[0]

        if section == "other" or block.name in {"h2", "h3", "h4", "hr"}:
            continue
        if block.name in {"ul", "ol"}:
            content = [" ".join(lines(item)) for item in block.find_all("li", recursive=False)]
            if block.name == "ol" and ingredients and not all(ingredient_line(item) for item in content):
                section = "instructions"
            elif recover and block.name == "ol" and section is None and any(STEP_START.match(item) for item in content):
                section = "instructions"
            elif block.name == "ul" and not ingredients and any(ingredient_line(item) for item in content):
                if section is None or sum(bool(ingredient_line(item)) for item in content) >= 2:
                    section = "ingredients"
        elif section is None and quantity_lines >= 2 and ingredient_line(first):
            section = "ingredients"
        elif section == "ingredients" and block.name in {"div", "p", "blockquote"}:
            # A prose paragraph after an ingredient list starts the method when no label was given.
            if ingredients and not ingredient_line(first) and (len(first) > 55 or STEP_START.match(first)) and (
                not recover or not COPIED_BULLET.match(first)
            ):
                section = "instructions"
        elif section is None and STEP_START.match(first):
            section = "instructions"

        values = [clean for value in content if (clean := LIST_PREFIX.sub("", value).strip())]
        if recover and section == "instructions":
            values = [re.sub(r"(\*\*|__)(.+?)\1", r"\2", value) for value in values if not REFERENCE.match(value)]
            if marker and values:
                values = [" ".join(values)]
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


def sections(blocks, title, *, recover=False):
    heading_role = recovery_category if recover else category
    groups = [(title, [])]
    for block in blocks:
        if block.name == "h2" and (heading := " ".join(lines(block))) and not heading_role(heading):
            groups.append((heading, []))
        else:
            groups[-1][1].append(block)

    candidates = [(name, recipe_details(items, recover=recover)) for name, items in groups if items]
    complete = [(name, data) for name, data in candidates if data.get("recipeIngredient") and data.get("recipeInstructions")]
    if complete:
        return complete, {}
    data = recipe_details(blocks, recover=recover)
    return ([(title, data)], {}) if data.get("recipeIngredient") and data.get("recipeInstructions") else ([], data)


def recipe_schemas(body, title, slug):
    blocks = [block for block in body.children if isinstance(block, Tag)]
    complete, partial = sections(blocks, title)
    if not complete:
        recovered_blocks = list(merge_section_fragments(list(recovery_blocks(body))))
        complete, _ = sections(recovered_blocks, title, recover=True)
    if not complete:
        if not (partial.get("recipeIngredient") or partial.get("recipeInstructions")):
            return []
        complete = [(title, partial)]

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
