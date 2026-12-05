#!/usr/bin/env python3
"""Render a private Notes snapshot and publish it to the recipe site."""

import argparse
import fcntl
from hashlib import sha256
import json
import logging
import os
from pathlib import Path
import plistlib
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from urllib.parse import quote, urlsplit

from bs4 import BeautifulSoup
from markdownify import MarkdownConverter
from PIL import Image, ImageOps, UnidentifiedImageError
from recipe_schema import category, recipe_schemas, schema_front_matter


ROOT = Path(__file__).resolve().parent.parent
REMOTE = "https://github.com/robot-assisted-projects/recipe_site.git"
BRANCH = "master"
LABEL = "org.robot-assisted-projects.recipe-site"
STATE = Path.home() / "Library" / "Application Support" / "Recipe Site"
PAGE_KEY = re.compile(r"^note_key: ([a-f0-9]{24})$", re.M)
PHOTO_NAME = re.compile(r"[a-f0-9]{24}-[a-f0-9]{24}\.jpg")
LIST_TAGS = {"ol", "ul"}
IMAGE_TAGS = {"img", "object", "attachment"}


def key(identifier):
    return sha256(identifier.encode()).hexdigest()[:24]


def slug(title):
    ascii_title = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", ascii_title).strip("-")[:88].rstrip("-") or "recipe"


def plain(text):
    return " ".join(text.split())


def safe_url(value):
    value = value.strip()
    try:
        url = urlsplit(value)
    except ValueError:
        return ""
    if url.scheme.lower() in {"https", "http"} and url.netloc:
        return quote(value, safe="/:?&=#%+@,;~!$[]-_.'*")
    return ""


def list_openers(soup):
    """Preserve both nested lists and a non-default first ordinal in Markdown."""
    for ordered in soup.find_all("ol"):
        if not re.fullmatch(r"[1-9]\d{0,8}", str(ordered.get("start", "1"))):
            ordered.attrs.pop("start", None)


def photo_asset(raw, target, conversion):
    try:
        image = Image.open(raw)
    except UnidentifiedImageError:
        subprocess.run(["/usr/bin/sips", "-s", "format", "png", raw, "--out", conversion],
                       check=True, capture_output=True, timeout=30,
                       env={**os.environ, "TMPDIR": str(conversion.parent)})
        image = Image.open(conversion)

    with image:
        pixels = ImageOps.exif_transpose(image).convert("RGBA")
        pixels.thumbnail((1800, 1800), Image.Resampling.LANCZOS)
        # The fresh canvas carries the image pixels without original attachment metadata.
        canvas = Image.new("RGB", pixels.size, "#fbf7ec")
        canvas.paste(pixels, mask=pixels.getchannel("A"))
        canvas.save(target, format="JPEG", quality=88, optimize=True)


def attachment_assets(note, snapshot, staged, existing):
    photos = {}
    links = {}
    failures = 0
    skipped = 0
    for item in note["attachments"]:
        cid = item["cid"].removeprefix("cid:").strip("<>")
        url = safe_url(item["url"])
        if url:
            if cid:
                links[cid] = url
            continue
        if not item["photo"]:
            skipped += 1
            continue

        filename = f"{key(note['id'])}-{key(item['id'])}.jpg"
        target = staged / filename
        try:
            raw = item.get("file", "")
            if not re.fullmatch(r"image-\d+", raw):
                raise OSError("Notes could not save this attachment")
            photo_asset(snapshot / raw, target, staged / "conversion.png")
        except (OSError, ValueError, Image.DecompressionBombError, subprocess.SubprocessError):
            target.unlink(missing_ok=True)
            if (existing / filename).is_file():
                shutil.copyfile(existing / filename, target)
            else:
                failures += 1
                continue

        alt = plain(Path(item["name"]).stem).replace("_", " ") or "Recipe photo"
        photos[cid or filename] = (f"../../assets/recipe-photos/{filename}", alt)
    return photos, links, skipped, failures


def visible_children(block):
    return [child for child in block.children
            if plain(child.get_text() if hasattr(child, "get_text") else str(child))]


def prepare_html(note, photos, links):
    soup = BeautifulSoup(note["html"], "html.parser")
    body = soup.body or soup
    for unwanted in body.find_all(["script", "style", "iframe", "form", "input", "video", "audio", "embed", "svg"]):
        unwanted.decompose()

    first = next((tag for tag in body.find_all(recursive=False) if plain(tag.get_text())), None)
    if first and first.name in {"h1", "h2", "div", "p"} and plain(first.get_text()) == plain(note["title"]):
        first.decompose()

    placed = set()
    for element in body.find_all(list(IMAGE_TAGS)):
        if not element.name:
            continue
        value = str(element.get("src") or element.get("data") or "")
        cid = value.removeprefix("cid:").strip("<>")
        if cid in photos:
            source, alt = photos[cid]
            replacement = soup.new_tag("img", src=source, alt=element.get("alt") or alt)
            placed.add(source)
            element.replace_with(replacement)
        elif cid in links:
            replacement = soup.new_tag("a", href=links[cid])
            replacement.string = plain(element.get_text(" ")) or links[cid]
            element.replace_with(replacement)
        elif element.name == "object" and element.contents:
            element.unwrap()
        else:
            element.decompose()

    for source, alt in photos.values():
        if source not in placed:
            paragraph = soup.new_tag("p")
            paragraph.append(soup.new_tag("img", src=source, alt=alt))
            body.append(paragraph)

    linked = set()
    for link in body.find_all("a"):
        original = str(link.get("href", ""))
        href = links.get(original.removeprefix("cid:").strip("<>")) or safe_url(original)
        if href:
            link.attrs = {"href": href}
            linked.add(href)
        else:
            link.unwrap()
    for href in dict.fromkeys(links.values()):
        if href not in linked:
            paragraph = soup.new_tag("p")
            anchor = soup.new_tag("a", href=href)
            anchor.string = href
            paragraph.append(anchor)
            body.append(paragraph)

    # Notes can represent a section label as a standalone bold line or a heading.
    for wrapper in body.find_all("div", recursive=False):
        children = visible_children(wrapper)
        if len(children) == 1 and getattr(children[0], "name", None) in {"h1", "h2", "h3", "h4"}:
            wrapper.replace_with(children[0].extract())
    recipe_section = False
    for block in body.find_all(["div", "p", "h1", "h2", "h3", "h4"], recursive=False):
        label = plain(block.get_text()).rstrip(":").casefold()
        visible = visible_children(block)
        standalone_bold = len(visible) == 1 and getattr(visible[0], "name", None) in {"b", "strong"}
        if not label and not block.find(["img", "table", "hr"]):
            block.decompose()
        elif label and re.fullmatch(r"[-—–_\/ ]{3,}", label):
            block.replace_with(soup.new_tag("hr"))
        elif block.name in {"h1", "h2", "h3", "h4"} or standalone_bold or category(label):
            if category(label):
                block.name = "h3" if recipe_section else "h2"
            else:
                block.name = "h2" if standalone_bold or block.name == "h1" else block.name
                recipe_section |= block.name == "h2"
            for emphasis in block.find_all(["b", "strong"], recursive=False):
                emphasis.unwrap()

    for empty in body.find_all("li"):
        if not plain(empty.get_text()) and not empty.find(list(IMAGE_TAGS | LIST_TAGS)):
            empty.decompose()
    list_openers(body)
    return body


def render(note, filename, photos, links):
    body = prepare_html(note, photos, links)
    converter = MarkdownConverter(heading_style="ATX", bullets="-", newline_style="backslash", escape_misc=True, wrap=False)
    markdown = "\n".join(line.rstrip() for line in converter.convert_soup(body).splitlines()).strip()
    if not markdown:
        return ""
    # Keep Notes text literal when Pages runs Liquid before Markdown.
    markdown = markdown.replace("{{", "&#123;{").replace("{%", "&#123;%")
    title = json.dumps(note["title"].strip() or "Untitled recipe", ensure_ascii=False)
    folder = json.dumps(" / ".join(note["folder"]), ensure_ascii=False)
    schemas = schema_front_matter(recipe_schemas(body, note["title"], filename.stem))
    return (f"---\nlayout: default\ntitle: {title}\nrecipe: true\n"
            f"permalink: /recipes/{filename.stem}/\nnote_key: {key(note['id'])}\n"
            f"recipe_folder: {folder}\n{schemas}---\n\n{markdown}\n")


def assign_paths(notes, recipe_dir):
    known = {}
    reserved = set()
    for path in sorted(recipe_dir.glob("*.md")):
        reserved.add(path.stem)
        match = PAGE_KEY.search(path.read_text(encoding="utf-8"))
        if match:
            known[match[1]] = path

    # Attach the existing test page to its permanent Notes identifier once.
    pilot = recipe_dir / "yeast-pancakes.md"
    yeast = [note for note in notes if note["title"].strip().casefold() == "yeast pancakes"]
    if pilot.is_file() and not PAGE_KEY.search(pilot.read_text(encoding="utf-8")) and len(yeast) == 1:
        known[key(yeast[0]["id"])] = pilot

    for note in sorted(notes, key=lambda item: (item["title"].casefold(), item["id"])):
        identifier = key(note["id"])
        if identifier in known:
            yield note, known[identifier]
            continue
        stem = slug(note["title"])
        if stem in reserved:
            stem = f"{stem}-{identifier[:10]}"
        if stem in reserved:
            raise ValueError(f"Conflicting recipe path: {stem}")
        reserved.add(stem)
        yield note, recipe_dir / f"{stem}.md"


def export(snapshot, checkout, exclusions=None):
    notes = json.loads((snapshot / "snapshot.json").read_text(encoding="utf-8"))["notes"]
    excluded_keys = set(json.loads(exclusions.read_text(encoding="utf-8"))) if exclusions and exclusions.is_file() else set()
    unlocked = [note for note in notes if not note["locked"]]
    eligible = [note for note in unlocked if key(note["id"]) not in excluded_keys]
    recipe_dir = checkout / "docs" / "recipes"
    photo_dir = checkout / "docs" / "assets" / "recipe-photos"
    recipe_dir.mkdir(parents=True, exist_ok=True)

    recipes = {}
    skipped = failures = 0
    with tempfile.TemporaryDirectory(prefix="render-", dir=snapshot) as temp:
        staged = Path(temp)
        for note, path in assign_paths(eligible, recipe_dir):
            photos, links, ignored, missing = attachment_assets(note, snapshot, staged, photo_dir)
            text = render(note, path, photos, links)
            if text:
                recipes[path] = text
            skipped += ignored
            failures += missing

        for path in recipe_dir.glob("*.md"):
            if path not in recipes and PAGE_KEY.search(path.read_text(encoding="utf-8")):
                path.unlink()
        for path, text in recipes.items():
            if not path.exists() or path.read_text(encoding="utf-8") != text:
                path.write_text(text, encoding="utf-8")

        assets = {path.name: path for path in staged.glob("*.jpg")}
        if assets:
            photo_dir.mkdir(parents=True, exist_ok=True)
        for path in photo_dir.glob("*.jpg"):
            if path.name not in assets and PHOTO_NAME.fullmatch(path.name):
                path.unlink()
        for name, path in assets.items():
            target = photo_dir / name
            if not target.exists() or target.read_bytes() != path.read_bytes():
                shutil.copyfile(path, target)

    logging.info("%s pages, %s photos, %s locked notes, %s excluded notes, %s empty notes, "
                 "%s other attachments, %s photos unavailable", len(recipes), len(assets),
                 len(notes) - len(unlocked), len(unlocked) - len(eligible), len(eligible) - len(recipes), skipped, failures)


def git(*args, cwd=None, check=True, capture=False):
    return subprocess.run(["/usr/bin/git", *map(str, args)], cwd=cwd, check=check, text=True,
                          capture_output=capture, timeout=180,
                          env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GH_PROMPT_DISABLED": "1"})


def publish(snapshot, state):
    with (state / "publish.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        mirror = state / "publisher.git"
        if not mirror.exists():
            with tempfile.TemporaryDirectory(prefix="clone-", dir=state) as temp:
                clone = Path(temp) / "publisher.git"
                git("clone", "--bare", "--single-branch", "--branch", BRANCH, REMOTE, clone)
                clone.rename(mirror)
        if git("--git-dir", mirror, "remote", "get-url", "origin", capture=True).stdout.strip() != REMOTE:
            raise ValueError("The publisher remote does not match the recipe site")
        git("--git-dir", mirror, "fetch", "origin", f"refs/heads/{BRANCH}")

        with tempfile.TemporaryDirectory(prefix="checkout-", dir=state) as temp:
            checkout = Path(temp) / "site"
            git("--git-dir", mirror, "worktree", "add", "--detach", checkout, "FETCH_HEAD")
            try:
                export(snapshot, checkout, state / "exclusions.json")
                git("add", "-A", "--", "docs", cwd=checkout)
                diff = git("diff", "--cached", "--quiet", cwd=checkout, check=False).returncode
                if diff == 0:
                    logging.info("Published recipes already match Notes")
                    return
                if diff != 1:
                    raise RuntimeError("Could not compare the generated recipes")
                git("diff", "--cached", "--check", cwd=checkout)
                git("commit", "-m", "Sync recipes from Apple Notes", cwd=checkout)
                gh = shutil.which("gh")
                if not gh:
                    raise RuntimeError("The publisher requires an authenticated GitHub CLI")
                git("-c", "credential.helper=", "-c", f"credential.helper=!{shlex.quote(gh)} auth git-credential",
                    "push", "origin", f"HEAD:refs/heads/{BRANCH}", cwd=checkout)
            finally:
                git("--git-dir", mirror, "worktree", "remove", "--force", checkout)


def install(state):
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    agents = Path.home() / "Library" / "LaunchAgents"
    agents.mkdir(exist_ok=True)
    plist = agents / f"{LABEL}.plist"
    reader = state / "read-notes.js"
    publisher = state / "sync-recipes.py"
    shutil.copyfile(ROOT / "scripts" / "read-notes.js", reader)
    shutil.copyfile(ROOT / "scripts" / "recipe_schema.py", state / "recipe_schema.py")
    shutil.copyfile(Path(__file__).resolve(), publisher)
    settings = {
        "Label": LABEL,
        "ProgramArguments": ["/usr/bin/osascript", "-l", "JavaScript", str(reader),
                             sys.executable, str(publisher), str(state)],
        "RunAtLoad": True,
        "StartCalendarInterval": {"Minute": 0},
        "LimitLoadToSessionType": "Aqua",
        "ProcessType": "Background",
        "Umask": 0o077,
        "EnvironmentVariables": {"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"},
        "StandardOutPath": str(state / "sync.log"),
        "StandardErrorPath": str(state / "sync.log"),
    }
    with plist.open("wb") as file:
        plistlib.dump(settings, file)
    subprocess.run(["/usr/bin/plutil", "-lint", plist], check=True)
    domain = f"gui/{os.getuid()}"
    service = f"{domain}/{LABEL}"
    loaded = subprocess.run(["/bin/launchctl", "print", service], capture_output=True).returncode == 0
    if loaded:
        subprocess.run(["/bin/launchctl", "bootout", service], check=True)
    subprocess.run(["/bin/launchctl", "bootstrap", domain, plist], check=True)
    logging.info("Installed the hourly agent: %s", plist)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    render_parser = modes.add_parser("export")
    render_parser.add_argument("snapshot", type=Path)
    render_parser.add_argument("checkout", type=Path)
    render_parser.add_argument("--exclusions", type=Path)
    publish_parser = modes.add_parser("publish")
    publish_parser.add_argument("snapshot", type=Path)
    publish_parser.add_argument("state", type=Path)
    install_parser = modes.add_parser("install")
    install_parser.add_argument("state", type=Path, nargs="?", default=STATE)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.mode == "export":
        export(args.snapshot, args.checkout, args.exclusions)
    elif args.mode == "publish":
        publish(args.snapshot, args.state)
    else:
        install(args.state)


if __name__ == "__main__":
    main()
