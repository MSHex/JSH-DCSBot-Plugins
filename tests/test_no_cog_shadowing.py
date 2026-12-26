"""
A plugin is a discord.py Cog. Defining a method with the name of one of Cog's
own internals replaces it, and the plugin fails at startup with an error that
points into discord.py, not at the plugin (jsh_ranks 1.12 named a helper
`_inject`: "Ranks._inject() got an unexpected keyword argument 'override'").

    python3 -B -m pytest -q tests/test_no_cog_shadowing.py
"""
import ast
import pathlib

# discord.ext.commands.Cog / CogMeta internals a subclass must not redefine.
RESERVED = {'_inject', '_eject', '_get_overridden_method', '_cog_unload',
            'get_commands', 'walk_commands', 'get_listeners', 'get_app_commands',
            'walk_app_commands', 'has_app_command_error_handler', 'has_error_handler',
            'qualified_name', 'description', 'listener'}

ROOT = pathlib.Path(__file__).resolve().parent.parent / 'plugins'


def test_no_plugin_redefines_cog_internals():
    clashes = []
    for path in sorted(ROOT.glob('*/commands.py')):
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            if isinstance(node, ast.ClassDef):
                for item in node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name in RESERVED:
                        clashes.append(f"{path.parent.name}: {node.name}.{item.name}")
    assert not clashes, clashes
