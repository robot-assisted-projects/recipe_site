# Recipes

GitHub Pages builds the site from `master:/docs`. The iCloud `Recipes` folder and its subfolders are the source for published recipes. Editing or moving a recipe inside that folder keeps its published URL. Password-protected notes and empty notes are skipped. The sync exports recipe photos and reports unavailable photos or unsupported attachments in its log.

Recipe pages include Schema.org Recipe JSON-LD for [Safari’s HomeView cooking experience](https://webkit.org/blog/18608/safari-on-apple-homeview/). Notes with separate recipe sections can supply multiple Recipe entries on one page. Ingredients, steps, images, yields, and times come from the note when available.

## Mac sync

A user LaunchAgent runs on login and at the top of each hour. It reads a complete Notes snapshot, renders Markdown, and pushes a commit to `master` when the generated pages change. The publisher uses a dedicated Git worktree and the Mac’s authenticated GitHub CLI. It logs each run in `~/Library/Application Support/Recipe Site/sync.log`.

The optional `exclusions.json` file in that same local folder holds the note keys for entries outside the publishing scope.

To install or refresh the job from this repository on a signed-in Mac with Python 3 and `gh`:

```sh
state="$HOME/Library/Application Support/Recipe Site"
install -d -m 700 "$state"
python3 -m venv "$state/venv"
"$state/venv/bin/python" -m pip install -r scripts/requirements.txt
"$state/venv/bin/python" scripts/sync-recipes.py install "$state"
```

macOS may ask for Automation permission for `osascript` to read Notes. To check again without waiting for the next hour:

```sh
launchctl kickstart "gui/$(id -u)/org.robot-assisted-projects.recipe-site"
```
