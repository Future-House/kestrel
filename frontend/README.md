# Volery

**See a Python codebase as a live map in your editor.** Volery is an extension for editors based on VS Code. It draws
repositories, packages, files and functions as blocks, links them by what they use and the data they pass, and opens
down to the source.

[![Checks](https://github.com/Future-House/volery/actions/workflows/checks.yml/badge.svg)](https://github.com/Future-House/volery/actions/workflows/checks.yml)
[![Node 26+](https://img.shields.io/badge/Node-26%2B-3776AB)](package.json)
[![Apache 2.0](https://img.shields.io/badge/License-Apache%202.0-2563EB)](LICENSE)

[Quickstart](#quickstart) &nbsp; [Read the map](#read-the-map) &nbsp; [Ask an agent](#ask-an-agent) &nbsp; [Develop](#develop)

Volery is at an early stage. It has been used only in Antigravity IDE 2.10.0 on macOS arm64.

## Quickstart

Install from source. You need Node 26, [uv](https://docs.astral.sh/uv/), and an editor based on VS Code 1.107 or later.

```bash
git clone https://github.com/Future-House/volery.git
cd volery
npm ci
npm run ty        # downloads ty, the Python language server that Volery runs
npm run package   # writes packages/shell-vscode/dist/volery.vsix
```

1. In your editor, run **Extensions: Install from VSIX** from the command palette and choose that file. It holds the ty
   program for the computer that built it, so it works only on that platform.
2. Open a folder with Python code, then click the Volery icon in the side bar.
3. The map opens in a tab. A folder with several repositories shows one block for each. A single project shows its
   packages.

After you install a newer build, run **Developer: Reload Window** in each open window.

To try the map in a browser with no editor, run it on the small project that the tests use, then open the address it
prints. You see three blocks: `scripts`, `shop` and `stock`.

```bash
npm run dev -- packages/engine/test/fixture
```

## Read the map

| To | Do this |
|---|---|
| See what a block uses and what uses it | Click it. |
| Open a block | Double-click it, or click it again. A function opens as source, with each call beside its line. |
| Go back up | Click the path at the top. |
| Select several blocks | Shift-click them. |
| Make room | Drag a block. This moves only the picture. **Reset layout** undoes it, and closing the tab forgets it. |
| Read a docstring and see how much uses a block | Rest the mouse on it. |
| Open a line in the editor | Double-click it in the source. |
| Find the open file on the map | Click the map button above the editor. |

- **Order:** Inside a repository, blocks run from left to right as data moves. A green arrow shows one function's result
  passed to another. A dashed block has no such evidence, so its place is a guess, to the right of what it uses. Between
  repositories, the most imported are on the left.
- **Size:** A taller block is used by more of the project.
- **Links:** Volery reads the code and never runs it. A call whose target it cannot find is drawn as unresolved, with
  the reason. A link to a method can point at the base class when a subclass overrides it.
- **Changes:** The map follows saved files. Volery adds no files to your project.

Not built yet: search, continuous zoom, links to data and configuration files, showing what the agent does, and review.
Tests are counted but not shown.

## Ask an agent

Select blocks and press **Add to chat**. Volery attaches one file, such as `aviary+ldp.md`, to the prompt box of
Antigravity's agent. It lists what is selected, where it is, and up to 60 links around it. Nothing is sent until you
send it, and you remove an attachment in the chat.

This works only in Antigravity, through a command that Google does not document, so an update can break it. The file is
in the editor's storage outside your project, and the agent may ask for permission to read it. If the chat cannot take
the file, the map says so.

## Develop

| Folder | Holds |
|---|---|
| `packages/engine` | Reads Python and finds links. No editor or interface code. |
| `packages/canvas` | Draws the map. No editor code. |
| `packages/ui` | The theme and components that the map uses. They come from [Feathers](https://github.com/Future-House/feathers), FutureHouse's design system, which is archived. The graph and code components were added here. |
| `packages/shell-vscode` | The extension: starts the engine and shows the canvas. |

```bash
npm run check      # types
npm test           # engine and canvas
npm run test:ide   # clicks through the map in a real editor
```

`test:ide` starts Antigravity from its usual place on macOS and does not run in CI. Set `VOLERY_IDE` to use another
editor's program, or `VOLERY_VSIX` to test a built package.

## Documentation

- [Issues](https://github.com/Future-House/volery/issues) is the place to report a bug or propose a change.
- The built package includes the licenses of the libraries inside it.

**Citation.** If you use Volery in research, cite [this repository](https://github.com/Future-House/volery) and record the commit SHA you ran.

**License.** [Apache 2.0](LICENSE).
