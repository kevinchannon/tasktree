"""Tasktree LSP server main entry point."""

import re
from pathlib import Path
from urllib.parse import unquote

from pygls.lsp.server import LanguageServer
from lsprotocol.types import (
    InitializeParams,
    InitializeResult,
    ServerCapabilities,
    CompletionOptions,
    TextDocumentSyncKind,
    DidOpenTextDocumentParams,
    DidChangeTextDocumentParams,
    DidCloseTextDocumentParams,
    CompletionParams,
    CompletionList,
    CompletionItem,
    CompletionItemKind,
)

import tasktree
from tasktree.lsp.builtin_variables import BUILTIN_VARIABLES
from tasktree.lsp.ts_context import parse_document
from tree_sitter import Tree
from tasktree.lsp.position_utils import (
    get_prefix_at_position,
    is_in_script_cmd,
    is_in_substitutable_field,
    is_in_deps_field,
    is_inside_open_template,
    get_task_at_position,
)
from tasktree.lsp.parser_wrapper import (
    extract_variables,
    extract_script_args,
    extract_task_args,
    extract_task_inputs,
    extract_task_outputs,
    extract_task_names,
    get_env_var_names,
)


def _is_inside_open_parens(prefix: str) -> bool:
    """Check if the cursor is inside unmatched parentheses in the prefix.

    Used to suppress task-name completions when the cursor is inside a
    parameterised dep argument list, e.g.::

        deps: [compile(arg1, <cursor>)]

    In that context the user is typing an argument value, not a task name,
    so offering task-name completions would be unhelpful.

    Args:
        prefix: Text from the start of the line up to the cursor position

    Returns:
        True if there are more opening parentheses than closing ones in the
        prefix (i.e. the cursor is inside an open paren group).
    """
    depth = 0
    for ch in prefix:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
    return depth > 0


def _uri_to_path(uri: str) -> str | None:
    """Convert a file:// URI to a filesystem path.

    Args:
        uri: Document URI (e.g. "file:///home/user/project/tasktree.yaml")

    Returns:
        Filesystem path string, or None if the URI is not a file:// URI.

    Note:
        On Windows, "file:///C:/path" would produce "/C:/path" (missing drive letter).
        This project primarily targets Unix/macOS, so this limitation is accepted.
    """
    if uri.startswith("file://"):
        return unquote(uri[len("file://"):])
    return None


__all__ = ["TasktreeLanguageServer", "main"]


class TasktreeLanguageServer(LanguageServer):
    """Language server for tasktree files.

    Phase 0 Implementation (Basic Structure):
    - Server initialization and I/O handling
    - Basic LSP protocol support via pygls

    Planned Capabilities (Future Phases):
    - Syntax validation for tasktree.yaml and tt.yaml files
    - Auto-completion for task names, dependencies, and built-in variables
    - Hover documentation for task definitions and variables
    - Go-to-definition for task references
    - Diagnostic messages for configuration errors
    - Code actions for common refactoring operations
    """

    def __init__(self, name: str, version: str):
        """Initialize the language server."""
        super().__init__(name, version)
        # Store document contents in memory
        self.documents: dict[str, str] = {}
        # Cache tree-sitter parse trees, one per open document URI.
        # Trees are re-parsed on every textDocument/didOpen and
        # textDocument/didChange notification so completion always has
        # access to the latest structural information.
        self.trees: dict[str, Tree] = {}
        # Store handler references for testing
        self.handlers: dict[str, callable] = {}


def create_server() -> TasktreeLanguageServer:
    """Create and configure the tasktree LSP server."""
    server = TasktreeLanguageServer("tasktree-lsp", tasktree.__version__)

    @server.feature("initialize")
    def initialize(params: InitializeParams) -> InitializeResult:
        """Handle LSP initialize request.

        Args:
            params: Client initialization parameters including process ID, root URI, and capabilities

        Returns:
            InitializeResult with server capabilities including text document sync
            (full mode) and completion provider with '.' as trigger character
        """
        return InitializeResult(
            capabilities=ServerCapabilities(
                text_document_sync=TextDocumentSyncKind.Full,
                completion_provider=CompletionOptions(
                    trigger_characters=["."],
                )
            )
        )

    @server.feature("shutdown")
    def shutdown() -> None:
        """Handle LSP shutdown request."""
        pass

    @server.feature("exit")
    def exit() -> None:
        """Handle LSP exit notification."""
        pass

    @server.feature("textDocument/didOpen")
    def did_open(params: DidOpenTextDocumentParams) -> None:
        """Handle document open notification.

        Stores the document text and its tree-sitter parse tree in memory
        for later processing.

        Args:
            params: Document open parameters containing URI and initial text content
        """
        uri = params.text_document.uri
        text = params.text_document.text
        server.documents[uri] = text
        server.trees[uri] = parse_document(text)

    @server.feature("textDocument/didChange")
    def did_change(params: DidChangeTextDocumentParams) -> None:
        """Handle document change notification.

        Updates the stored document text and re-parses the tree-sitter tree
        when changes occur.  Operates in full sync mode where the entire
        document content is sent.

        Args:
            params: Document change parameters containing URI and content changes
        """
        uri = params.text_document.uri
        # In full sync mode, we get the entire document in the first change
        if params.content_changes:
            text = params.content_changes[0].text
            server.documents[uri] = text
            server.trees[uri] = parse_document(text)

    @server.feature("textDocument/didClose")
    def did_close(params: DidCloseTextDocumentParams) -> None:
        """Handle document close notification.

        Removes the closed document and its cached tree-sitter parse tree
        from memory to prevent unbounded growth in long-running sessions.

        Args:
            params: Document close parameters containing the document URI
        """
        uri = params.text_document.uri
        server.documents.pop(uri, None)
        server.trees.pop(uri, None)

    def _get_deps_partial_from_prefix(prefix: str) -> str:
        """Extract the partial task name being typed in a deps field.

        Handles both multi-line list items ("  - task_partial") and
        single-line flow style ("deps: [task1, task_partial").

        Args:
            prefix: Text from the start of the line up to the cursor

        Returns:
            The partial task name string (may be empty if cursor is right
            after a separator with no typed characters yet).
        """
        # Multi-line list item: "    - task_partial"
        list_item_match = re.search(r"-\s+(\S*)$", prefix)
        if list_item_match:
            return list_item_match.group(1)
        # Single-line flow style: "deps: [task1, task_partial" or "deps: [task_partial"
        flow_match = re.search(r"[\[,]\s*(\S*)$", prefix)
        if flow_match:
            return flow_match.group(1)
        return ""

    def _complete_template_variables(
        prefix: str,
        template_prefix: str,
        variable_names: list[str],
        variable_kind: str,
    ) -> CompletionList:
        """Shared logic for template variable completion.

        Args:
            prefix: The text prefix up to the cursor position
            template_prefix: The template prefix to match (e.g., "{{ tt." or "{{ var.")
            variable_names: List of available variable names
            variable_kind: Description of variable type (e.g., "Built-in" or "User")

        Returns:
            CompletionList containing matching completion items, or empty list if no matches
        """
        if template_prefix not in prefix:
            return CompletionList(is_incomplete=False, items=[])

        # Extract the partial variable name after the template prefix
        prefix_start = prefix.rfind(template_prefix)
        template_rest = prefix[prefix_start:]

        # Check we haven't closed the template yet
        if "}}" in template_rest:
            close_index = template_rest.index("}}")
            # If }} is before or at the prefix end, we're outside the template
            if close_index <= len(template_prefix):
                return CompletionList(is_incomplete=False, items=[])

        partial = prefix[prefix_start + len(template_prefix):]

        # Strip any trailing }} from partial if present
        if "}}" in partial:
            partial = partial[:partial.index("}}")]

        # Filter variables by partial match
        items = []
        for var_name in variable_names:
            if var_name.startswith(partial):
                # Extract the variable prefix for the detail (e.g., "tt" or "var")
                var_prefix = template_prefix.replace("{{ ", "").replace(".", "")
                items.append(
                    CompletionItem(
                        label=var_name,
                        kind=CompletionItemKind.Variable,
                        detail=f"{variable_kind} variable: {{{{ {var_prefix}.{var_name} }}}}",
                        insert_text=var_name,
                    )
                )

        return CompletionList(is_incomplete=False, items=items)

    @server.feature("textDocument/completion")
    def completion(params: CompletionParams) -> CompletionList:
        """Handle completion request.

        Provides context-aware completions for tasktree YAML files.
        Currently supports:
        - tt.* built-in variable completion
        - var.* user-defined variable completion
        - arg.* task argument completion (only inside substitutable fields), also
          in ad hoc scripts
        - env.* environment variable completion (valid anywhere in the file)
        - self.inputs.* named input completion (only inside substitutable fields)
        - self.outputs.* named output completion (only inside substitutable fields)
        - Task name completion inside deps fields (excludes current task)

        Completion behavior:
        - Completions filter by partial match after the prefix (e.g., "{{ var.my" → only "my*" variables)
        - Returns empty list if template is already closed (cursor after }})
        - Trailing }} in partial names are automatically stripped for matching
        - arg.*, self.inputs.*, and self.outputs.* completions are scoped to the current task
        - env.* completions come from the current process environment (sorted alphabetically)
        - The tree-sitter parse tree is cached per document and reused across all
          extraction and position calls within a single completion request

        Args:
            params: Completion request parameters containing document URI and cursor position

        Returns:
            CompletionList containing matching completion items, or empty list if no matches
        """
        uri = params.text_document.uri
        position = params.position

        # Get the document text and cached tree
        if uri not in server.documents:
            return CompletionList(is_incomplete=False, items=[])

        text = server.documents[uri]
        tree = server.trees.get(uri)
        if tree is None:
            # Fallback: parse on demand if tree was not cached (should not
            # happen in normal operation after didOpen / didChange)
            tree = parse_document(text)
            server.trees[uri] = tree

        # Get the prefix up to the cursor
        prefix = get_prefix_at_position(text, position)

        # Try tt.* built-in variable completion (uses only constants, no parse needed)
        if "{{ tt." in prefix:
            return _complete_template_variables(
                prefix, "{{ tt.", BUILTIN_VARIABLES, "Built-in"
            )

        # Try var.* user-defined variable completion
        if "{{ var." in prefix:
            variables = extract_variables(tree)
            return _complete_template_variables(
                prefix, "{{ var.", variables, "User"
            )

        # Try env.* environment variable completion (valid anywhere, no scoping)
        if "{{ env." in prefix:
            env_vars = get_env_var_names()
            return _complete_template_variables(
                prefix, "{{ env.", env_vars, "Environment"
            )

        # Try arg.* task argument completion (cmd, working_dir, outputs, deps)
        if "{{ arg." in prefix:
            if not is_in_substitutable_field(tree, position):
                return CompletionList(is_incomplete=False, items=[])

            # Outside any task, this can be an ad hoc script
            task_name = get_task_at_position(tree, position)
            if task_name is None:
                if not is_in_script_cmd(text, position):
                    return CompletionList(is_incomplete=False, items=[])
                return _complete_template_variables(
                    prefix, "{{ arg.", extract_script_args(tree), "Script argument"
                )

            args = extract_task_args(tree, task_name)
            return _complete_template_variables(
                prefix, "{{ arg.", args, "Task argument"
            )

        # Try self.inputs.* named input completion
        if "{{ self.inputs." in prefix:
            if not is_in_substitutable_field(tree, position):
                return CompletionList(is_incomplete=False, items=[])

            task_name = get_task_at_position(tree, position)
            if task_name is None:
                return CompletionList(is_incomplete=False, items=[])

            inputs = extract_task_inputs(tree, task_name)
            return _complete_template_variables(
                prefix, "{{ self.inputs.", inputs, "Task input"
            )

        # Try self.outputs.* named output completion
        if "{{ self.outputs." in prefix:
            if not is_in_substitutable_field(tree, position):
                return CompletionList(is_incomplete=False, items=[])

            task_name = get_task_at_position(tree, position)
            if task_name is None:
                return CompletionList(is_incomplete=False, items=[])

            outputs = extract_task_outputs(tree, task_name)
            return _complete_template_variables(
                prefix, "{{ self.outputs.", outputs, "Task output"
            )

        # Task name completion in deps field (when not inside a {{ }} template
        # and not inside parentheses of a parameterised dep argument list).
        # All template-prefix checks above have already returned, so if we reach
        # here and the cursor is in a deps field we know the user is typing a
        # plain task name (not a template variable or a positional argument value).
        if (
            is_in_deps_field(tree, position)
            and not is_inside_open_template(prefix)
            and not _is_inside_open_parens(prefix)
        ):
            # Resolve the document path so we can follow imports
            file_path = _uri_to_path(uri)
            base_path = str(Path(file_path).parent) if file_path else None

            # Get all available task names, including from imported files
            all_task_names = extract_task_names(tree, base_path)

            # Exclude the current task (a task cannot depend on itself)
            current_task = get_task_at_position(tree, position)
            available_tasks = [t for t in all_task_names if t != current_task]

            # Filter by whatever partial name the user has already typed
            partial = _get_deps_partial_from_prefix(prefix)
            # CompletionItemKind.Reference is used here because lsprotocol does not
            # define a dedicated "task" kind.  Reference is the closest semantic fit
            # (a task name that is being referenced in a dependency list) and
            # produces a distinct icon in most editors, making task completions
            # visually distinguishable from variable completions (Kind.Variable).
            items = [
                CompletionItem(
                    label=task_name,
                    kind=CompletionItemKind.Reference,
                    detail=f"Task: {task_name}",
                    insert_text=task_name,
                )
                for task_name in available_tasks
                if task_name.startswith(partial)
            ]
            return CompletionList(is_incomplete=False, items=items)

        return CompletionList(is_incomplete=False, items=[])

    # Store handler references for testing
    server.handlers["initialize"] = initialize
    server.handlers["shutdown"] = shutdown
    server.handlers["exit"] = exit
    server.handlers["textDocument/didOpen"] = did_open
    server.handlers["textDocument/didChange"] = did_change
    server.handlers["textDocument/didClose"] = did_close
    server.handlers["textDocument/completion"] = completion

    return server


def main() -> None:
    """Start the tasktree LSP server."""
    server = create_server()
    server.start_io()


if __name__ == "__main__":
    main()
