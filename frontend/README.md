# Kestrel's interface

This folder holds the browser interface of [`kestrel workspace`](../docs/usage.md#open-the-workspace) and a code map for editors based on VS Code. The code map began as Volery, and the extension keeps that name.

| Folder | Holds |
|---|---|
| `packages/workspace` | The workspace page: campaigns, tasks, checks, files, and controls. |
| `packages/canvas` | Draws graphs. `drawing.tsx` draws blocks and links of any kind, and `app.tsx` is the code map. |
| `packages/engine` | Reads Python and finds links. No editor or interface code. |
| `packages/ui` | The theme and components. They come from [Feathers](https://github.com/Future-House/feathers), FutureHouse's design system, which is archived. The graph and code components were added here. |
| `packages/shell-vscode` | The editor extension: starts the engine and shows the code map. |
| `protocol-review` | The offline run review, which is built separately from Feathers. |

## Develop

You need Node 26 and [uv](https://docs.astral.sh/uv/).

```bash
npm ci
npm run ty         # downloads ty, the Python language server, for the tests and the extension
npm run check      # types
npm test           # engine, canvas and workspace
npm run workspace  # writes the page and the engine into ../src/kestrel/workspace/assets
node packages/workspace/test/browser.mjs   # works through a campaign in Chrome with scripted agents
```

The browser test uses the Python in `../.venv`, which needs Kestrel with its `workspace` extra. Set `KESTREL_PYTHON` or `KESTREL_CHROME` to use other programs, and pass a folder to keep screenshots.

## Use the map in an editor

The extension has been used only in Antigravity IDE 2.10.0 on macOS arm64. `npm run package` writes `packages/shell-vscode/dist/volery.vsix`, which holds the ty program for the computer that built it and works only on that platform.

1. In your editor, run **Extensions: Install from VSIX** from the command palette and choose that file.
2. Open a folder with Python code, then click the Volery icon in the side bar.

After you install a newer build, run **Developer: Reload Window** in each open window. `npm run test:ide` clicks through the map in a real editor. It starts Antigravity from its usual place on macOS and does not run in CI. Set `VOLERY_IDE` to use another editor's program, or `VOLERY_VSIX` to test a built package.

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
