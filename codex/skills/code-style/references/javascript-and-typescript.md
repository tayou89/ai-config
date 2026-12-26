# JavaScript and TypeScript Rules

Rules of the `code-style` skill that JavaScript and TypeScript share, for `.js`, `.jsx`, `.ts`, `.tsx`, and their module variants. The skill's other rules apply too, "Imports at File Top Only" among them, and the `typescript` skill adds the TypeScript-only rules.

## Strict Equality Only

Always use `===`/`!==`. Never use `==`/`!=`.

## Nullish Checks

For null+undefined checks, prefer in this order:

1. **Truthy check** (default): `if (value)` / `if (!value)` — when `0`, `""`, `false` are NOT valid values
2. **Explicit comparison** (when `0`/`""`/`false` are valid): `value === undefined || value === null` (or `value !== undefined && value !== null`)

## File Top Structure: import → type → interface → const

Order file top sections with **one blank line** between sections:
1. **import / require**
2. **type aliases and interface definitions** (one contiguous section)
3. **const/let declarations**

## Import Ordering

Order imports by group, no blank lines between groups:

1. **Node.js built-ins** (`events`, `fs`, `path`, `net`, etc.)
2. **External packages** (`axios`, `lodash`, `ws`, etc.)
3. **Internal modules** (relative `./` `../` imports)
4. **Internal constants** (large destructured imports from a shared constants module)
5. **`import type`** (always last)

Multiline destructured imports (4+ items) use one item per line with trailing comma.

## No Unnecessary `return undefined`

When return type includes `undefined`, don't write `else { return undefined; }` or `else { return; }`. Just omit the else block.

## Remove Unnecessary async

Don't add `async` to functions that don't use `await`.

## Sync Return When Signature Allows

When the signature accepts both sync and async (`() => Promise<T> | void`), write sync logic without `Promise.resolve()` wrap or `async` keyword.

## Prefer const

Use `const` unless the variable is actually reassigned. `let` only for reassigned variables.

## await Over Promise Chains

Use `async/await` + `try/catch` instead of `.then().catch()`.

## Floating Promises in Fan-out Callbacks

Inside fire-and-forget callbacks (forEach without await, event-emitter listeners, setInterval): never leave a Promise unhandled. Use `await Promise.allSettled([...].map(fn))` with per-result `if rejected` log for parallel fan-out, or `for-of + await + try/catch` for sequential. Per-promise `.catch()` chaining is forbidden — violates "Don't mix await with .catch()" and returns void instead of propagating reject to the caller's try-catch.

## Await Only Thenables

Never `await` a function with `void` or non-Promise return — silent no-op masking a sync/async mismatch. Verify callee's return type before adding `await`. If the caller needs completion or failure propagation, give the callee a truthful Promise-returning contract and await its internal work. For intentional background scheduling, preserve that contract and handle failures at its owner. Remove unnecessary async only when doing so preserves the public return contract.

## throw Over Promise.reject

In async functions: use `throw` not `Promise.reject`. Use `await this.send()` not `return this.send()`. Never use `new Promise(async (resolve, reject) => ...)` anti-pattern.

## Variable Scope at try-catch Boundaries

`let`/`const` declared inside `try` are not visible in `catch`/`finally` (block-scoped) — declare them outside `try` when shared across blocks, and inside the block when used only there.
