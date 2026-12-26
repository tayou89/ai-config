const figma = (function guardProtectedPages(api, protectedPages, recordCommand) {
    const PAGE_TYPE = 'PAGE';
    const DOCUMENT_TYPE = 'DOCUMENT';
    const TYPE_KEY = 'type';
    const PARENT_KEY = 'parent';
    const ID_KEY = 'id';
    const THEN_KEY = 'then';
    const NEXT_KEY = 'next';
    const SELECTION_KEY = 'selection';
    const ANNOTATIONS_KEY = 'annotations';
    const RESOLVED_TYPE_KEY = 'resolvedType';
    const VARIABLE_IDS_KEY = 'variableIds';
    const SET_LABEL_KEY = 'setLabel';
    const SET_COLOR_KEY = 'setColor';
    const CREATE_PREFIX = 'create';
    const IMPORT_PREFIX = 'import';
    const MOVE_LOCAL_PREFIX = 'moveLocal';
    const STYLE_WORD = 'Style';
    const STYLE_TYPES = ['PAINT', 'TEXT', 'EFFECT', 'GRID'];
    const COPY_METHODS = ['clone', 'createInstance'];
    const MOVE_METHODS = ['appendChild', 'insertChild'];
    const READ_PREFIX = /^(get|find|has|is|load|export|screenshot|query|resolve)(?=[A-Z]|$)/;
    const READ_METHODS = [
        'values',
        'first',
        'last',
        'toArray',
        'map',
        'filter',
        'each',
        'forEach',
        NEXT_KEY,
        'setCurrentPageAsync',
        'listAvailableFontsAsync',
        'scrollAndZoomIntoView',
        'toString',
        'toLocaleString',
        'toJSON',
        'valueOf',
        'propertyIsEnumerable',
        'slice',
        'some',
        'every',
        'reduce',
        'includes',
        'indexOf',
        'at',
    ];
    const REFUSED_API_METHODS = ['triggerUndo'];
    const PURE_VARIABLE_METHODS = [
        'createVariableAlias',
        'createVariableAliasByIdAsync',
        'setBoundVariableForPaint',
        'setBoundVariableForEffect',
        'setBoundVariableForLayoutGrid',
    ];
    const PAGELESS_CREATORS = [
        'createPage',
        'createPageDivider',
        'createImage',
        'createImageAsync',
        'createVideoAsync',
    ];
    const proxies = new WeakMap();
    const originals = new WeakMap();
    const shadowTargets = new WeakMap();
    const handler = {
        get: readProperty,
        set: writeProperty,
        defineProperty: defineOwnProperty,
        deleteProperty: deleteOwnProperty,
        has: (shadow, property) => Reflect.has(shadowTargets.get(shadow), property),
        ownKeys: (shadow) => Reflect.ownKeys(shadowTargets.get(shadow)),
        getOwnPropertyDescriptor: describeOwnProperty,
        getPrototypeOf: (shadow) => Reflect.getPrototypeOf(shadowTargets.get(shadow)),
    };

    function isObject(value) {
        return (typeof value === 'object' || typeof value === 'function') && value !== null;
    }

    function isNode(value) {
        return isObject(value) && TYPE_KEY in value && PARENT_KEY in value && ID_KEY in value;
    }

    function isStyle(value) {
        return isObject(value) && TYPE_KEY in value && !(PARENT_KEY in value) && STYLE_TYPES.includes(value.type);
    }

    function isAnnotationCategory(value) {
        return SET_LABEL_KEY in value && SET_COLOR_KEY in value;
    }

    function isFileWideKind(value) {
        return RESOLVED_TYPE_KEY in value || VARIABLE_IDS_KEY in value || isAnnotationCategory(value) || isStyle(value);
    }

    function isResource(value) {
        return isObject(value) && ID_KEY in value && isFileWideKind(value);
    }

    function isPlainObject(value) {
        const prototype = isObject(value) ? Object.getPrototypeOf(value) : undefined;

        return prototype === Object.prototype || prototype === null;
    }

    function isBuiltInValue(value) {
        const isBinary = ArrayBuffer.isView(value) || value instanceof ArrayBuffer;

        return isBinary || value instanceof Date || value instanceof RegExp;
    }

    function isThenable(value) {
        return THEN_KEY in value && typeof value.then === 'function';
    }

    function isCollection(value) {
        return Symbol.iterator in value && !(NEXT_KEY in value) && !isBuiltInValue(value);
    }

    function isFileWideApi(value) {
        return value === api.variables || (ANNOTATIONS_KEY in api && value === api.annotations);
    }

    function isReadName(name) {
        return typeof name === 'symbol' || READ_METHODS.includes(name) || READ_PREFIX.test(name);
    }

    function readPageId(node) {
        let current = node;

        while (current && current.type !== PAGE_TYPE) {
            current = current.parent;
        }
        return current ? current.id : '';
    }

    function isProtected(value) {
        return isNode(value) && protectedPages.includes(readPageId(value));
    }

    function hasProtected(value) {
        if (Array.isArray(value)) {
            return value.some(hasProtected);
        } else if (isPlainObject(value)) {
            return Object.values(value).some(hasProtected);
        } else {
            return isProtected(value);
        }
    }

    function isCurrentPageProtected() {
        return protectedPages.includes(api.currentPage.id);
    }

    function refuse(action) {
        const pages = protectedPages.join(', ');

        throw new Error(
            `Page guard refused ${String(action)} before it ran: pages ${pages} and file-wide variables, styles, annotation categories, and library imports change only after this task's review is recorded. Work on another page until then; once the review is finished, run ${recordCommand} in the Bash tool.`,
        );
    }

    function checkFileWideCall(target, name) {
        const isPureCall = target === api.variables && PURE_VARIABLE_METHODS.includes(name);

        if (isFileWideApi(target) && !isPureCall) {
            refuse(name);
        }
    }

    function isRefusedApiCall(name, values) {
        const isFileWideName = [IMPORT_PREFIX, MOVE_LOCAL_PREFIX].some((prefix) => name.startsWith(prefix));
        const isRefusedName = isFileWideName || name.includes(STYLE_WORD) || REFUSED_API_METHODS.includes(name);
        const isPageCreation = name.startsWith(CREATE_PREFIX) && !PAGELESS_CREATORS.includes(name);

        return isRefusedName || (isPageCreation && isCurrentPageProtected()) || hasProtected(values);
    }

    function checkApiCall(target, name, values) {
        if (target === api && isRefusedApiCall(name, values)) {
            refuse(name);
        }
    }

    function checkResourceCall(target, name) {
        if (isResource(target)) {
            refuse(name);
        }
    }

    function isRefusedNodeCall(target, name, values) {
        const isCopy = COPY_METHODS.includes(name) && target.type !== PAGE_TYPE;
        const isMoveOut = MOVE_METHODS.includes(name) && hasProtected(values);
        const isProtectedWrite = !isCopy && (isMoveOut || isProtected(target));

        return target.type === DOCUMENT_TYPE || (isCopy && isCurrentPageProtected()) || isProtectedWrite;
    }

    function checkNodeCall(target, name, values) {
        if (isNode(target) && isRefusedNodeCall(target, name, values)) {
            refuse(name);
        }
    }

    function checkCollectionCall(target, name) {
        if (!isNode(target) && target !== api && isCollection(target) && [...target].some(isProtected)) {
            refuse(name);
        }
    }

    function checkCall(target, name, values) {
        if (!isReadName(name)) {
            checkFileWideCall(target, name);
            checkApiCall(target, name, values);
            checkResourceCall(target, name);
            checkNodeCall(target, name, values);
            checkCollectionCall(target, name);
        }
    }

    function checkWrite(target, property) {
        const isDocument = isNode(target) && target.type === DOCUMENT_TYPE;

        if (isResource(target) || isDocument || (isProtected(target) && property !== SELECTION_KEY)) {
            refuse(`setting ${String(property)}`);
        }
    }

    function callMethod(target, name, method, values) {
        const originalValues = values.map(unwrap);

        checkCall(target, name, originalValues);
        return wrap(Reflect.apply(method, target, originalValues));
    }

    function readProperty(shadow, property) {
        const target = shadowTargets.get(shadow);
        const value = Reflect.get(target, property, target);

        if (typeof value === 'function') {
            return (...values) => callMethod(target, property, value, values);
        } else {
            return wrap(value);
        }
    }

    function writeProperty(shadow, property, value) {
        const target = shadowTargets.get(shadow);

        checkWrite(target, property);
        return Reflect.set(target, property, unwrap(value), target);
    }

    function defineOwnProperty(shadow, property, descriptor) {
        const target = shadowTargets.get(shadow);

        checkWrite(target, property);
        return Reflect.defineProperty(target, property, unwrap(descriptor));
    }

    function deleteOwnProperty(shadow, property) {
        const target = shadowTargets.get(shadow);

        checkWrite(target, property);
        return Reflect.deleteProperty(target, property);
    }

    function describeOwnProperty(shadow, property) {
        const target = shadowTargets.get(shadow);
        const descriptor = Reflect.getOwnPropertyDescriptor(target, property);

        if (descriptor) {
            const value = wrap(target[property]);

            return { configurable: true, enumerable: descriptor.enumerable, writable: true, value };
        }
    }

    function unwrap(value) {
        if (originals.has(value)) {
            return originals.get(value);
        } else if (typeof value === 'function') {
            return function callWithGuardedValues(...values) {
                return unwrap(value.apply(wrap(this), values.map(wrap)));
            };
        } else if (Array.isArray(value)) {
            return value.map(unwrap);
        } else if (isPlainObject(value)) {
            return Object.fromEntries(Object.entries(value).map(([key, entry]) => [key, unwrap(entry)]));
        } else {
            return value;
        }
    }

    function makeProxy(value) {
        const shadow = {};
        const proxy = new Proxy(shadow, handler);

        shadowTargets.set(shadow, value);
        proxies.set(value, proxy);
        originals.set(proxy, value);
        return proxy;
    }

    function isWrappable(value) {
        return isObject(value) && typeof value !== 'function' && !originals.has(value) && !isBuiltInValue(value);
    }

    function wrapObject(value) {
        if (isThenable(value)) {
            return value.then(wrap);
        } else if (Array.isArray(value)) {
            return value.map(wrap);
        } else {
            return proxies.get(value) || makeProxy(value);
        }
    }

    function wrap(value) {
        if (isWrappable(value)) {
            return wrapObject(value);
        } else {
            return value;
        }
    }

    return wrap(api);
})(globalThis.figma, __PROTECTED_PAGES__, __RECORD_COMMAND__);
