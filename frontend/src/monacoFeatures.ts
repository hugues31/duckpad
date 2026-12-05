/**
 * The editing features of the code editors. Monaco's `editor` entry point
 * provides a bare editor: each feature below registers its commands, keyboard
 * shortcuts and widgets. Features with no use in Duckpad, such as color
 * pickers, code lenses or inline completions, are left out of the bundle.
 */
import "monaco-editor/editor/browser/coreCommands.js";
import "monaco-editor/features/codeEditor/register";
import "monaco-editor/features/diffEditor/register";
// Typing: brackets, comments (Ctrl+/), indentation, snippets and suggestions.
import "monaco-editor/features/bracketMatching/register";
import "monaco-editor/features/comment/register";
import "monaco-editor/features/indentation/register";
import "monaco-editor/features/snippet/register";
// The suggest entry point registers inline completions. The popup has its own controller.
import "monaco-editor/editor/contrib/suggest/browser/suggestController.js";
import "monaco-editor/features/parameterHints/register";
import "monaco-editor/features/hover/register";
// Quick fixes for the problems Duckpad locates (Ctrl+.).
import "monaco-editor/features/codeAction/register";
// Navigation and selection: find and replace, folding, problems (F8), multiple cursors.
import "monaco-editor/features/find/register";
import "monaco-editor/features/folding/register";
import "monaco-editor/features/gotoError/register";
import "monaco-editor/features/multicursor/register";
import "monaco-editor/features/smartSelect/register";
import "monaco-editor/features/lineSelection/register";
import "monaco-editor/features/wordHighlighter/register";
// Editing commands: lines, words, clipboard, drag and drop, cursor history.
import "monaco-editor/features/linesOperations/register";
import "monaco-editor/features/wordOperations/register";
import "monaco-editor/features/wordPartOperations/register";
import "monaco-editor/features/clipboard/register";
import "monaco-editor/features/contextmenu/register";
import "monaco-editor/features/cursorUndo/register";
import "monaco-editor/features/dnd/register";
// Accessibility: Ctrl+M lets Tab move the focus; read-only editors say so.
import "monaco-editor/features/toggleTabFocusMode/register";
import "monaco-editor/features/readOnlyMessage/register";
// The command palette (F1) and Go to Line (Ctrl+G).
import "monaco-editor/features/quickHelp/register";
import "monaco-editor/features/gotoLine/register";
import "monaco-editor/features/quickCommand/register";
import "monaco-editor/editor/common/standaloneStrings.js";
// The icons of the suggestion list, find widget and hovers.
import "monaco-editor/features/codicon/register";
