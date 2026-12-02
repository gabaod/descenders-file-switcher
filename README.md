# Descenders Simple File Switcher (Python)
based off of grzess888 - DSFS Dev / DESC 3rd  Simple File Switcher.

## Run
Double-click `run_switcher.bat` (or `python app.py`). On start it reads `requirements.txt` and
pip-installs anything missing (PySide6, PyOpenGL, numpy) - needs internet the first time only.

## Folder layout (everything next to each other, in your Descenders folder)
    CustomGear/                  <- the game's live folders (written to by the app)
    File Switcher Library/       <- your packs (any depth; new folders are picked up on Refresh)
    models/                      <- exported 3D models (*.npz)
    app.py  switcher_core.py  viewer3d.py  texture_browser.py  bootstrap.py  requirements.txt
    switcher_config.json         <- created/updated automatically
    export_models.py             <- only needed for Settings > IMPORT .BLEND MODELS

## Pack rules
* A folder directly inside a category that contains files is a pack. A folder that only contains
  folders is a group; its children are listed as `Group/Pack`.
* A new folder directly inside `File Switcher Library` becomes a new category (column + texture-browser tab).
  Its live folder is `CustomGear/<same name>`.
* Equipping copies the pack (including sub-folders) into `CustomGear/<category>`; Original empties it.
