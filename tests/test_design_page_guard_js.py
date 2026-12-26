#!/usr/bin/env python3
"""Tests for scripts/design-page-guard.js, the page guard put before design-tool code, run in Node against a stand-in
for Figma's plugin API.

The stand-in copies the traits the guard met in Figma (a scratch-file trial, 2026-12-27): API properties that may
not be redefined, nodes that find their page through their parents, copies that land on the current page, and
variable objects that throw on a property they lack. It shows what the guard refuses and lets through; whether
Figma's own objects behave the same is what that trial showed, recorded in the plan. The guard runs with its spacing
collapsed, as the hook puts it before the code.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, ClassVar

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPOSITORY_ROOT / "scripts"))

from design_pages import ProtectedFile, build_guard, collapse_spacing

NODE = shutil.which("node")
ENCODING = "utf-8"
REFUSED = "refused"
RAN = "ran"
STAND_IN = r"""
let nextId = 10;
class QueryResult {
    constructor(nodes) {
        this.nodes = nodes;
    }
    *[Symbol.iterator]() {
        yield* this.nodes;
    }
    set(properties) {
        this.nodes.forEach((node) => Object.assign(node, properties));
        return this;
    }
    some(test) {
        return this.nodes.some(test);
    }
}
class Node {
    constructor(type, name, parent) {
        this.id = type === 'PAGE' || type === 'DOCUMENT' ? name : String(nextId++) + ':1';
        this.type = type;
        this.name = name;
        this.parent = null;
        this.children = [];
        this.width = 100;
        if (parent) {
            parent.appendChild(this);
        }
    }
    appendChild(child) {
        if (child.parent) {
            child.parent.children = child.parent.children.filter((node) => node !== child);
        }
        child.parent = this;
        this.children = [...this.children, child];
    }
    remove() {
        this.parent.children = this.parent.children.filter((node) => node !== this);
        this.parent = null;
    }
    resize(width) {
        this.width = width;
    }
    clone() {
        const place = this.type === 'PAGE' ? document : api.currentPage;
        return new Node(this.type, this.name + ' copy', place);
    }
    setPluginData(key, value) {
        this[key] = value;
    }
    async exportAsync() {
        return new Uint8Array([137, 80, 78, 71]);
    }
    query() {
        return new QueryResult(this.findAll(() => true));
    }
    createInstance() {
        const instance = new Node('INSTANCE', this.name, api.currentPage);
        instance.mainComponent = this;
        return instance;
    }
    findAll(test) {
        const found = [];
        const visit = (node) => {
            node.children.forEach((child) => {
                if (test(child)) {
                    found.push(child);
                }
                visit(child);
            });
        };
        visit(this);
        return found;
    }
}
const document = new Node('DOCUMENT', '0:0', null);
const pages = ['0:1', '1:2', '1:3'].map((id) => new Node('PAGE', id, document));
const frame = new Node('FRAME', 'screen', pages[0]);
const rectangle = new Node('RECTANGLE', 'box', frame);
const component = new Node('COMPONENT', 'button', pages[1]);
const work = new Node('FRAME', 'candidate', pages[2]);
const variantSet = new Node('COMPONENT_SET', 'chip', pages[1]);
const variant = new Node('COMPONENT', 'chip=on', variantSet);
const textStyle = { id: 'S:1', type: 'TEXT', name: 'body', remove: () => undefined };
const variableData = { id: 'VariableID:1', name: 'size', resolvedType: 'FLOAT', value: 10 };
const variable = new Proxy(variableData, {
    get: (target, property) => {
        if (typeof property === 'string' && property !== 'then' && !(property in target)) {
            throw new Error('no such property ' + String(property) + ' on variable');
        }
        return target[property];
    },
});
variableData.setValueForMode = (value) => {
    variableData.value = value;
};
variableData.resolveForConsumer = () => ({ value: variableData.value, resolvedType: variableData.resolvedType });
const category = {
    id: 'Category:1',
    label: 'note',
    setLabel: (label) => {
        category.label = label;
    },
    setColor: () => undefined,
    remove: () => styles.push('category removed'),
};
let currentPage = pages[0];
const styles = [];
const api = {};
Object.defineProperty(api, 'currentPage', { get: () => currentPage, enumerable: true });
Object.defineProperty(api, 'root', { value: document, enumerable: true });
Object.defineProperty(api, 'variables', {
    value: Object.freeze({
        getVariableByIdAsync: async () => variable,
        createVariableAlias: (target) => ({ type: 'VARIABLE_ALIAS', id: target.id }),
        createVariable: () => {
            throw new Error('a variable was created');
        },
    }),
    enumerable: true,
});
api.setCurrentPageAsync = async (page) => {
    currentPage = page;
};
api.getNodeByIdAsync = async (id) => [document, ...document.findAll(() => true)].find((node) => node.id === id);
api.createFrame = () => new Node('FRAME', 'new', currentPage);
api.createTextStyle = () => styles.push('text');
api.getLocalTextStylesAsync = async () => [textStyle];
api.moveLocalTextStyleAfter = () => styles.push('moved');
api.moveLocalTextFolderAfter = () => styles.push('folder moved');
api.annotations = {
    addAnnotationCategoryAsync: async () => styles.push('category'),
    getAnnotationCategoriesAsync: async () => [category],
};
api.triggerUndo = () => styles.push('undo');
Object.freeze(api);
globalThis.figma = api;
"""
CASES = r"""
const outcomes = {};
const messages = {};
const attempt = async (label, action) => {
    try {
        await action();
        outcomes[label] = 'ran';
    } catch (error) {
        outcomes[label] = error.message.startsWith('Page guard refused') ? 'refused' : 'failed: ' + error.message;
        messages[label] = error.message;
    }
};
const frame = await figma.getNodeByIdAsync('10:1');
const rectangle = await figma.getNodeByIdAsync('11:1');
const component = await figma.getNodeByIdAsync('12:1');
const work = await figma.getNodeByIdAsync('13:1');
const variantId = '15:1';
const variable = await figma.variables.getVariableByIdAsync('VariableID:1');
await attempt('rename protected', () => {
    frame.name = 'x';
});
await attempt('resize protected', () => frame.resize(10));
await attempt('remove through a callback', () => frame.findAll(() => true).forEach((node) => node.remove()));
await attempt('move protected out', () => work.appendChild(rectangle));
await attempt('create on protected current page', () => figma.createFrame());
await attempt('clone onto protected current page', () => frame.clone());
await attempt('variable value', () => variable.setValueForMode(20));
await attempt('variable create', () => figma.variables.createVariable('x'));
await attempt('text style', () => figma.createTextStyle());
await attempt('rename the protected page', () => {
    figma.currentPage.name = 'x';
});
const [style] = await figma.getLocalTextStylesAsync();
await attempt('rename a style', () => {
    style.name = 'x';
});
await attempt('move a style', () => figma.moveLocalTextStyleAfter(style, null));
await attempt('move a style folder', () => figma.moveLocalTextFolderAfter('body', null));
await attempt('add an annotation category', () => figma.annotations.addAnnotationCategoryAsync({ label: 'x' }));
await attempt('write file data', () => figma.root.setPluginData('key', 'value'));
const [annotationCategory] = await figma.annotations.getAnnotationCategoriesAsync();
await attempt('rename an annotation category', () => annotationCategory.setLabel('x'));
await attempt('remove an annotation category', () => annotationCategory.remove());
await attempt('undo', () => figma.triggerUndo());
await attempt('test a query', () => figma.currentPage.query().some((node) => node.name === 'box'));
await attempt('change a resolved value', () => {
    const resolved = variable.resolveForConsumer(frame);
    resolved.value = 0;
});
await attempt('set through a query', () => figma.currentPage.query().set({ name: 'x' }));
await attempt('iterate a query', () => {
    outcomes.queried = [...figma.currentPage.query()].map((node) => node.name);
});
await attempt('export bytes', async () => {
    const bytes = await frame.exportAsync();
    outcomes.bytes = [ArrayBuffer.isView(bytes), [...bytes].length];
});
await attempt('text of a node', () => {
    outcomes.text = `${frame}`;
});
await attempt('read protected', () => [frame.name, frame.children.length, rectangle.parent.name, variable.name]);
await attempt('select on protected page', () => {
    figma.currentPage.selection = [frame];
});
await attempt('alias', () => figma.variables.createVariableAlias(variable));
await attempt('switch to work page', () => figma.setCurrentPageAsync(figma.root.children[2]));
await attempt('create on work page', () => work.appendChild(figma.createFrame()));
await attempt('clone onto work page', () => frame.clone().resize(320));
await attempt('instance onto work page', () => component.createInstance());
await attempt('copy a variant inside its set', async () => {
    const chipVariant = await figma.getNodeByIdAsync(variantId);
    chipVariant.clone();
});
await attempt('change main component', () => {
    const [instance] = figma.currentPage.findAll((node) => node.type === 'INSTANCE');
    instance.mainComponent.name = 'x';
});
await attempt('edit work', () => {
    work.name = 'y';
    work.resize(50);
});
const raw = globalThis.figma;
const state = {
    frameName: raw.root.children[0].children[0].name,
    frameWidth: raw.root.children[0].children[0].width,
    rectangleParent: raw.root.children[0].children[0].children.map((node) => node.name),
    protectedChildren: raw.root.children[0].children.length,
    componentName: raw.root.children[1].children[0].name,
    variantCount: raw.root.children[1].children[1].children.length,
    styleName: textStyle.name,
    fileChanges: styles.length,
    fileData: raw.root.key === undefined,
    pageName: raw.root.children[0].name,
    workName: raw.root.children[2].children[0].name,
    categoryLabel: category.label,
};
return { outcomes, messages, state };
"""
PROTECTED_RESULTS = (
    "rename protected",
    "resize protected",
    "remove through a callback",
    "move protected out",
    "create on protected current page",
    "clone onto protected current page",
    "variable value",
    "variable create",
    "text style",
    "rename the protected page",
    "rename a style",
    "move a style",
    "move a style folder",
    "add an annotation category",
    "write file data",
    "rename an annotation category",
    "remove an annotation category",
    "undo",
    "set through a query",
    "change main component",
)
ALLOWED_RESULTS = (
    "read protected",
    "select on protected page",
    "alias",
    "switch to work page",
    "create on work page",
    "clone onto work page",
    "instance onto work page",
    "edit work",
    "iterate a query",
    "export bytes",
    "text of a node",
    "test a query",
    "change a resolved value",
    "copy a variant inside its set",
)
RECORD_COMMAND_PART = "design-review-record.py --file-key AbCdEfGhIjKlMnOpQrStUv"


@unittest.skipUnless(NODE, "node is not installed")
class DesignPageGuardScriptTest(unittest.TestCase):
    result: ClassVar[dict[str, Any]]

    @classmethod
    def setUpClass(cls) -> None:
        guard = collapse_spacing(build_guard(ProtectedFile("AbCdEfGhIjKlMnOpQrStUv", ("0:1", "1:2"), (), ())))
        program = STAND_IN + "(async () => {\n" + guard + "\n" + CASES + "})().then((result) => "
        program += "console.log(JSON.stringify(result)), (error) => { console.error(error); process.exit(1); });\n"

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "guard-cases.js"

            path.write_text(program, encoding=ENCODING)
            result = subprocess.run([str(NODE), str(path)], capture_output=True, text=True, check=True)
        cls.result = json.loads(result.stdout)

    def test_writes_to_protected_pages_and_file_wide_resources_are_refused(self) -> None:
        for label in PROTECTED_RESULTS:
            with self.subTest(label=label):
                self.assertEqual(self.result["outcomes"][label], REFUSED)

    def test_reads_and_work_on_other_pages_run(self) -> None:
        for label in ALLOWED_RESULTS:
            with self.subTest(label=label):
                self.assertEqual(self.result["outcomes"][label], RAN)

    def test_refused_writes_leave_the_protected_pages_as_they_were(self) -> None:
        state = self.result["state"]

        self.assertEqual(state["frameName"], "screen")
        self.assertEqual(state["frameWidth"], 100)
        self.assertEqual(state["rectangleParent"], ["box"])
        self.assertEqual(state["protectedChildren"], 1)
        self.assertEqual(state["componentName"], "button")
        self.assertEqual(state["pageName"], "0:1")
        self.assertEqual(state["workName"], "y")
        self.assertEqual(state["variantCount"], 1)
        self.assertEqual(state["categoryLabel"], "note")
        self.assertEqual(state["styleName"], "body")
        self.assertEqual(state["fileChanges"], 0)
        self.assertTrue(state["fileData"])

    def test_reads_return_what_the_design_tool_returns(self) -> None:
        outcomes = self.result["outcomes"]

        self.assertEqual(outcomes["queried"], ["screen", "box"])
        self.assertEqual(outcomes["bytes"], [True, 4])
        self.assertEqual(outcomes["text"], "[object Object]")

    def test_a_refusal_names_the_record_command(self) -> None:
        self.assertIn(RECORD_COMMAND_PART, self.result["messages"]["rename protected"])

    def test_the_guard_has_no_line_comments(self) -> None:
        guard = build_guard(ProtectedFile("AbCdEfGhIjKlMnOpQrStUv", ("0:1",), (), ()))

        self.assertNotIn("//", guard.replace("://", ""))


if __name__ == "__main__":
    unittest.main()
