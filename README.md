# Pattern

A Python reimplementation of *Pattern*, the nonogram game from
[Simon Tatham's Portable Puzzle Collection](https://www.chiark.greenend.org.uk/~sgtatham/puzzles/).

You get a grid and, beside each row and above each column, the lengths of its
runs of black squares, in order. Work out the colour of every square.

![A partly solved 15x15 puzzle](screenshot.png)

The whole game is a single file, `pattern.py`. It needs only Python 3 and
tkinter, with nothing to compile.

## Why?

- The Flatpak package of the original collection depends on a runtime that is
  no longer supported, so it can't be installed any more.
- I only wanted this one game from the collection.

## Running

```sh
python3 pattern.py                # random 15x15 puzzle
python3 pattern.py 20x30          # another size: width x height
python3 pattern.py 15x15#12345    # puzzle from a random seed
python3 pattern.py 2x2:1/1/1/1,ac # puzzle from a game ID
python3 pattern.py saved.sav      # saved game
```

Some Linux distributions package tkinter separately:

| System          | Command                             |
|-----------------|-------------------------------------|
| Fedora          | `sudo dnf install python3-tkinter`  |
| Debian, Ubuntu  | `sudo apt install python3-tk`       |
| Arch            | `sudo pacman -S tk`                 |
| macOS, Homebrew | `brew install python-tk`            |

The python.org installers for Windows and macOS already include it.

The game has been tested on Linux only. Windows and macOS are handled in the
code but have not been tried.

Two options work without a GUI, and without tkinter:

```sh
python3 pattern.py --generate 5 20x20      # print 5 game IDs
python3 pattern.py --solve 15x15#12345     # print the solution
```

### KDE menu entry

On KDE Plasma 6, run this from the repository directory:

```sh
./kde-install.sh
```

It installs the game, an icon and a menu entry for the current user, under
`~/.local`. Root is not needed. To uninstall:

```sh
rm ~/.local/bin/pattern.py \
   ~/.local/share/applications/pattern-nonogram.desktop \
   ~/.local/share/icons/hicolor/scalable/apps/pattern_nonogram.svg
```

## Controls

| Action                         | Mouse                         | Keyboard              |
|--------------------------------|-------------------------------|-----------------------|
| Black                          | Left click or drag            | Ctrl + arrows         |
| White                          | Right click or drag           | Shift + arrows        |
| Undecided (grey)               | Middle click, Shift + click   | Ctrl + Shift + arrows |
| Move the cursor                |                               | Arrows                |
| Cycle the square at the cursor |                               | Enter, Space          |
| New game                       | Game menu                     | N                     |
| Undo, redo                     | Game menu                     | U, R                  |
| Quit                           | Game menu                     | Q                     |

Dragging paints a line in black or white, or a rectangle in grey.

A clue turns red when its row or column contradicts it. The puzzle counts as
solved once every square is filled in, including the white ones.

## Compatibility with the original

Random seeds, game IDs and save files are interchangeable with the original:
the same seed gives the same puzzle. This was checked against the C code on
1440 seeds of various sizes, and by exchanging save files in both directions.

As in the original, every generated puzzle has a unique solution and can be
solved by looking at one row or column at a time.

Differences:

- There is no printing and no preferences dialog.
- Generating a large puzzle can be cancelled with Esc.
- *Solve* takes into account white squares given in advance in a game ID, which
  the original ignores. Generated puzzles never contain such squares.

## Licence

MIT, like the original from which this is derived. See [LICENSE](LICENSE).
