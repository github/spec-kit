"""The YAML dialect and schema of Codex's ``agents/openai.yaml``.

Codex reads ``openai.yaml`` with serde_yaml, which follows the YAML 1.2 core
schema. PyYAML's YAML 1.1 rules would turn ``display_name: On`` into ``True``
and ``010`` into 8, changing user values on a round trip.
"""

from __future__ import annotations

import re
from typing import Any

import yaml

_YAML11_ONLY_TAGS = {
    f"tag:yaml.org,2002:{name}"
    for name in ("bool", "int", "float", "timestamp", "value", "merge")
}
# Key tags with a YAML 1.1 meaning that serde_yaml ignores: it applies no merges.
_TEXT_KEY_TAGS = {"tag:yaml.org,2002:merge", "tag:yaml.org,2002:value"}
_YAML12_RESOLVERS = (
    ("tag:yaml.org,2002:bool", r"true|True|TRUE|false|False|FALSE", "tTfF"),
    ("tag:yaml.org,2002:int", r"[-+]?[0-9]+|0o[0-7]+|0x[0-9a-fA-F]+", "-+0123456789"),
    (
        "tag:yaml.org,2002:float",
        r"[-+]?(?:\.[0-9]+|[0-9]+(?:\.[0-9]*)?)(?:[eE][-+]?[0-9]+)?"
        r"|[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN)",
        "-+0123456789.",
    ),
)


class Yaml12Loader(yaml.SafeLoader):
    """Safe loader that resolves plain scalars by the YAML 1.2 core schema."""

    def __init__(self, stream: Any) -> None:
        super().__init__(stream)
        self._prepared: set[yaml.Node] = set()

    def construct_document(self, node: yaml.Node) -> Any:
        if isinstance(node, yaml.MappingNode):
            self._keep_text_spelling(node)
        return super().construct_document(node)

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        if isinstance(node, yaml.MappingNode):
            self._prepare_mapping(node)
        return super().construct_mapping(node, deep=deep)

    def _prepare_mapping(self, node: yaml.MappingNode) -> None:
        """Keep ``node``'s merge keys as text and check that its keys are distinct, once."""
        # A dict keeps one of two keys Python treats as equal, such as ``true``
        # and ``1``, or a key given twice; rewriting would drop the other.
        # serde_yaml rejects a repeated key too.
        if node in self._prepared:
            return
        self._prepared.add(node)
        seen: set[Any] = set()
        for key_node, _ in node.value:
            if key_node.tag in _TEXT_KEY_TAGS:
                key_node.tag = _STR_TAG
            key = self.construct_object(key_node, deep=True)
            try:
                if key in seen:
                    raise yaml.constructor.ConstructorError(
                        None, None,
                        "found keys that collide, such as a repeated key or both true and 1",
                        key_node.start_mark,
                    )
                seen.add(key)
            except TypeError:  # unhashable; the base constructor reports it
                continue

    def _keep_text_spelling(self, root: yaml.MappingNode) -> None:
        """Load Codex's text fields that resolve to booleans as their source text.

        serde_yaml reads a text field as the scalar's text, so Codex sees
        ``default_prompt: TRUE`` as ``TRUE``; constructed as ``True``, it would
        be written back as ``true``. Numbers keep their text through ``Int``
        and ``Float``. Every node from the root down to a changed value is
        copied rather than edited, so an alias of any of them elsewhere, such
        as a boolean policy field or another key naming ``interface``'s
        anchor, still loads as written.
        """
        self._prepare_mapping(root)
        index, interface = _mapping_item(root, "interface")
        if isinstance(interface, yaml.MappingNode):
            self._prepare_mapping(interface)
            _replace_value(root, index, self._bools_as_text(interface, _INTERFACE_TEXT))
        index, dependencies = _mapping_item(root, "dependencies")
        if not isinstance(dependencies, yaml.MappingNode):
            return
        self._prepare_mapping(dependencies)
        tools_index, tools = _mapping_item(dependencies, "tools")
        if not isinstance(tools, yaml.SequenceNode):
            return
        items = []
        for tool in tools.value:
            if isinstance(tool, yaml.MappingNode):
                self._prepare_mapping(tool)
                tool = self._bools_as_text(tool, _TOOL_TEXT)
            items.append(tool)
        if all(new is old for new, old in zip(items, tools.value)):
            return
        tools = yaml.SequenceNode(
            tools.tag, items, tools.start_mark, tools.end_mark, flow_style=tools.flow_style,
        )
        dependencies = self._copy_mapping(dependencies)
        _replace_value(dependencies, tools_index, tools)
        _replace_value(root, index, dependencies)

    def _bools_as_text(
        self, node: yaml.MappingNode, fields: tuple[str, ...],
    ) -> yaml.MappingNode:
        """``node``, or a copy whose ``fields`` that resolve to booleans are strings."""
        copy = None
        for index, (key_node, value_node) in enumerate(node.value):
            if (
                key_node.tag == _STR_TAG and key_node.value in fields
                and isinstance(value_node, yaml.ScalarNode) and value_node.tag == _BOOL_TAG
            ):
                copy = copy or self._copy_mapping(node)
                copy.value[index] = (key_node, yaml.ScalarNode(
                    _STR_TAG, value_node.value, value_node.start_mark, value_node.end_mark,
                    style=value_node.style,
                ))
        return copy or node

    def _copy_mapping(self, node: yaml.MappingNode) -> yaml.MappingNode:
        """A copy of prepared ``node`` with its own list of pairs, marked prepared."""
        copy = yaml.MappingNode(
            node.tag, list(node.value), node.start_mark, node.end_mark,
            flow_style=node.flow_style,
        )
        self._prepared.add(copy)
        return copy


_STR_TAG = "tag:yaml.org,2002:str"
_BOOL_TAG = "tag:yaml.org,2002:bool"


def _mapping_item(node: yaml.MappingNode, key: str) -> tuple[int, yaml.Node | None]:
    """The index and value of text key ``key`` in a prepared mapping."""
    for index, (key_node, value_node) in enumerate(node.value):
        if key_node.tag == _STR_TAG and key_node.value == key:
            return index, value_node
    return -1, None


def _replace_value(node: yaml.MappingNode, index: int, value: yaml.Node) -> None:
    if node.value[index][1] is not value:
        node.value[index] = (node.value[index][0], value)


Yaml12Loader.yaml_implicit_resolvers = {
    first: [(tag, rx) for tag, rx in resolvers if tag not in _YAML11_ONLY_TAGS]
    for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}


class _Yaml12Dumper(yaml.SafeDumper):
    """Safe dumper that also quotes strings YAML 1.2 would read as non-strings."""


for _tag, _pattern, _first in _YAML12_RESOLVERS:
    for _cls in (Yaml12Loader, _Yaml12Dumper):
        _cls.add_implicit_resolver(_tag, re.compile(f"^(?:{_pattern})$"), list(_first))


_YAML12_BOOL = re.compile(_YAML12_RESOLVERS[0][1])
_YAML12_INT = re.compile(_YAML12_RESOLVERS[1][1])
_YAML12_FLOAT = re.compile(_YAML12_RESOLVERS[2][1])


# Numbers remember their source text, so ``1.10`` or ``007`` is written back
# unchanged rather than as ``1.1`` or ``7``.
class Int(int):
    text: str


class Float(float):
    text: str


def _construct_bool(loader: Yaml12Loader, node: yaml.ScalarNode) -> bool:
    text = loader.construct_scalar(node)
    if not _YAML12_BOOL.fullmatch(text):  # an explicit ``!!bool`` in a YAML 1.1 form
        raise yaml.constructor.ConstructorError(
            None, None, f"found {text!r} tagged !!bool, which Codex does not read as a boolean",
            node.start_mark,
        )
    return text.lower() == "true"


def _construct_int(loader: Yaml12Loader, node: yaml.ScalarNode) -> int:
    text = loader.construct_scalar(node)
    if not _YAML12_INT.fullmatch(text):  # an explicit ``!!int`` in another form
        return loader.construct_yaml_int(node)
    if text.startswith(("0o", "0x")):
        number = Int(int(text[2:], 8 if text[1] == "o" else 16))
    else:
        number = Int(int(text, 10))
    number.text = text
    return number


def _construct_float(loader: Yaml12Loader, node: yaml.ScalarNode) -> float:
    text = loader.construct_scalar(node)
    if not _YAML12_FLOAT.fullmatch(text):  # an explicit ``!!float`` in another form
        return loader.construct_yaml_float(node)
    number = Float(float(text.lower().replace(".inf", "inf").replace(".nan", "nan")))
    number.text = text
    return number


Yaml12Loader.add_constructor(_BOOL_TAG, _construct_bool)
Yaml12Loader.add_constructor("tag:yaml.org,2002:int", _construct_int)
Yaml12Loader.add_constructor("tag:yaml.org,2002:float", _construct_float)
_Yaml12Dumper.add_representer(
    Int, lambda dumper, data: dumper.represent_scalar("tag:yaml.org,2002:int", data.text)
)
_Yaml12Dumper.add_representer(
    Float, lambda dumper, data: dumper.represent_scalar("tag:yaml.org,2002:float", data.text)
)


def dump(data: dict[str, Any]) -> str:
    return yaml.dump(data, Dumper=_Yaml12Dumper, sort_keys=False, allow_unicode=True)


# Shapes from Codex's ``SkillMetadataFile`` (codex-rs/skills/src/metadata.rs)
# and ``SkillInterfaceFile`` (interface.rs). A mismatch makes Codex ignore the
# whole file, policy included. Text fields must be scalars, which serde_yaml
# reads as text whatever they resolve to; their length and content are not
# checked, since Codex drops just that field when they fail. ``products``
# entries must be text, but their values are not checked, so a newer Codex value
# is never rejected here.
_INTERFACE_TEXT = (
    "display_name", "short_description", "icon_small", "icon_large", "brand_color", "default_prompt",
)
_TOOL_TEXT = ("type", "value", "description", "transport", "command", "url")
# ``DependencyOAuth.callback_port`` is a ``u16``, read as ``callbackPort`` or,
# by alias, ``callback_port``; serde rejects both spellings in one mapping.
_CALLBACK_PORT_KEYS = ("callbackPort", "callback_port")
_MAX_PORT = 65535


def _type_name(value: Any) -> str:
    return {Int: "int", Float: "float", type(None): "null"}.get(type(value), type(value).__name__)


def schema_errors(data: dict[str, Any]) -> list[str]:
    errors: list[str] = []

    def expect(value: Any, kind: type, label: str, *, optional: bool = True) -> bool:
        if (optional and value is None) or isinstance(value, kind):
            return value is not None
        name = "a mapping" if kind is dict else "a list"
        errors.append(f"'{label}' must be {name}, got {_type_name(value)}")
        return False

    def expect_text(mapping: dict[Any, Any], fields: tuple[str, ...], prefix: str) -> None:
        for field in fields:
            value = mapping.get(field)
            if isinstance(value, (dict, list, set, frozenset)):
                errors.append(f"'{prefix}.{field}' must be text, got {_type_name(value)}")

    def expect_port(oauth: dict[Any, Any], prefix: str) -> None:
        present = [key for key in _CALLBACK_PORT_KEYS if key in oauth]
        if len(present) > 1:
            errors.append(f"'{prefix}' must not set both callbackPort and callback_port")
        for key in present:
            value = oauth[key]
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, int):
                errors.append(f"'{prefix}.{key}' must be an integer port, got {_type_name(value)}")
            elif not 0 <= value <= _MAX_PORT:
                errors.append(f"'{prefix}.{key}' must be between 0 and {_MAX_PORT}, got {value}")

    interface = data.get("interface")
    if expect(interface, dict, "interface"):
        expect_text(interface, _INTERFACE_TEXT, "interface")
    dependencies = data.get("dependencies")
    if expect(dependencies, dict, "dependencies"):
        # ``tools`` and ``products`` may be missing, but Codex reads an
        # explicit null as a list of the wrong type.
        tools = dependencies.get("tools", [])
        if expect(tools, list, "dependencies.tools", optional=False):
            for index, tool in enumerate(tools):
                label = f"dependencies.tools[{index}]"
                # A list item is required, so ``null`` is not an absent field.
                if expect(tool, dict, label, optional=False):
                    expect_text(tool, _TOOL_TEXT, label)
                    oauth = tool.get("oauth")
                    if expect(oauth, dict, f"{label}.oauth"):
                        expect_port(oauth, f"{label}.oauth")
    policy = data.get("policy")
    if expect(policy, dict, "policy"):
        products = policy.get("products", [])
        if expect(products, list, "policy.products", optional=False):
            # Codex reads each entry as a product name, so any string is kept
            # (a newer Codex value is never rejected), but not null or a list.
            for index, product in enumerate(products):
                if not isinstance(product, str):
                    errors.append(f"'policy.products[{index}]' must be text, got {_type_name(product)}")
    return errors
