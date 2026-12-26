---
name: typescript
description: Apply personal TypeScript and TSX conventions for type safety, module interoperability, ownership, and verification.
---

<!-- Adapted from skills/typescript/SKILL.md at 0189c48684504bf7a4095d653cbf016a71bb0d7a, skills/typescript/references/examples-and-procedures.md at baf1863c778a24cf97a93dbb19afa1a98dd8654d -->
<!-- Left out or changed on purpose (audited 2026-11-24):
- The opening authorization line, and the scope paragraph that covers TSX, uses the installed toolchain, and lets typescript-migration lead on behavior preservation: Codex permissions and codex/MIGRATION.md, "Clarified Technical Assumptions".
- The "JavaScript and TypeScript" rules stay in code-style: its references/javascript-and-typescript.md holds them, with "Imports at File Top Only" in its SKILL.md. This skill's reference examples sit beside their rules.
- "Build Quality" adjusts a lint rule only for a demonstrated false positive, "Source and Build Artifacts" checks the build before treating a .js file as generated, and "ESModule Syntax" checks the real module output: codex/MIGRATION.md, "Clarified Technical Assumptions".
- "Build Procedure" runs an output build within authorized scope instead of asking each time: codex/MIGRATION.md, "Repeated plan/build/commit approvals".
- "Generic Variance — Plan-Time Check" is a shorter Codex wording of the same rule and its reference example (codex/MIGRATION.md, "Clarified Technical Assumptions").
- "Honest Nullability + Guard Narrowing" narrows with guards that keep valid falsy values, which "Nullish Checks" requires.
-->

# TypeScript Rules

Follow the current user request, applicable project instructions, and Codex permissions. Existing explicit authorization remains valid; do not ask again for the same approved action. These are personal working conventions, not universal language requirements.

Apply these rules to TypeScript and TSX code. Use the project's installed toolchain and configuration; commands below are examples, not permission to download dependencies. The type-only migration skill takes precedence for behavior preservation and legacy module interoperability.

## Build Quality

- Maintain `npx tsc --noEmit` with **0 errors**
- Run `eslint` on changed `.ts` files before commit — **0 errors** required. Warnings from original JS code patterns are acceptable.
- Target **0 IDE warnings** (ESLint, TS hints). Fix code; adjust a lint rule only for a demonstrated false positive, not to hide a real problem.
- Disable JS-native ESLint rules (`no-unused-vars`, `no-use-before-define`, `no-shadow`) that false-positive in TS. Use `@typescript-eslint/` equivalents.

## Build Procedure

Before running `tsc` build (output generation):
1. **Style check**: verify code-style compliance (all rules, not a subset)
2. **`npx tsc --noEmit`**: confirm 0 type errors
3. **`eslint`**: confirm 0 errors on changed `.ts` files
4. **Review checkpoint**: show the change and confirm that output generation is authorized; reuse existing explicit authorization
5. **`npx tsc` build**: generate .js/.js.map only after approval

**Run an output-generating build only within the authorized scope.** Read-only type checks and lint are routine verification; do not stop to request the same approval again.

## Source and Build Artifacts

When `.ts` and `.js` coexist, inspect build configuration and history to determine whether `.js` is generated. Edit the source rather than a confirmed generated file. If the repository tracks generated outputs, regenerate and commit the matching source and outputs together. Include `.js`, source maps, and incremental build metadata only when the repository intentionally tracks them; do not add ignored artifacts.

## ESModule Syntax

Prefer `import`/`export`. Inspect tsconfig, package module type, compiler version, and actual consumers; TypeScript output is not necessarily CommonJS. Verify runtime interoperability rather than assuming it.

**require format in TS files**: When `require()` is needed (module with JS consumers), use `import X = require(...)` form only. Never mix `const X = require(...)` with import statements.

**Module with no JS consumers** → `import X from '...'` or `import { X } from '...'`
**Module with JS consumers** → `import X = require('...')`
**Type only** → `import type { X } from '...'`

**Named import for partial values**: With `esModuleInterop: true`, destructure at import time — don't create intermediate variables. Exceptions: `export = X` modules (tsc 2497), full module reference needed (`typeof module.FIELD`), single-value exports.

## Named Export (No Default Export)

Always use named exports. Never `export default`. Enforces import name consistency, IDE refactoring accuracy, and multi-export consistency.

## No import * (CJS Namespace Exception)

Don't use `import * as X`. Use named imports. **Exception**: CJS modules where `module.exports = { a: {...}, b: {...} }` makes the module itself a namespace (e.g. `jsmodbus`).

## Type Safety

- **`as const`**: Use for immutable constant data (lookup tables, configs). If `readonly` compatibility issues arise, adjust the **receiving interface** to accept `readonly`, don't remove `as const`.
- **`readonly` propagation**: Declare non-mutated array/object params as `readonly`.
- **Type narrowing first**: Prefer type guards, generics, and interface design over `as` casts.
- **Specific types**: Define concrete interfaces instead of `Record<string, unknown>`, `object`, `any`. Use base interface + extends for shared/individual fields. Get approval with justification if loose types are unavoidable.

## Access Modifiers and Naming

- **`public`**: Omit keyword (TS default)
- **`protected`**: Explicit. For subclass-accessed members.
- **`private`**: Explicit. For class-internal members.

Internal-only members are `private` or `protected`.

**`_` prefix**: Applied to `private` and `protected` members (properties and methods). Not applied to `public` members.

**Class member order**: follow code-style's full static/instance and access-level ordering; within instance members, properties precede the constructor and methods.

## Uniform Category Conventions

Same-category modules (devices, controllers, drivers) must share the **same level of type definition, naming patterns, and class structure**. Don't make one module specific while others are loose. When upgrading type precision, upgrade all in the category together.

## Typed Event/Callback Systems

Design event bus/emitter/callback systems with **typed EventMap** so callback params are never `unknown`/`any`. Get approval if unavoidable.

## Discriminated Unions for Typed Dispatch

When a value's type depends on another field (command→parameter, action→payload, type→data), use a **discriminated union (DU)** to eliminate `unknown` at compile-time. Assertion helpers only validate at runtime and leave `unknown` in the type system — future code will add `as` casts again.

Group commands by parameter shape; use `Exclude` for the no-parameter remainder. Access `event.command` and `event.parameter` on the object (not destructured) so TypeScript narrowing works.

```ts
type CmdValue = (typeof CMD)[keyof typeof CMD];
type Event = { sid: string } & (
    | { command: typeof CMD.MOVE; parameter: number }
    | { command: typeof CMD.SET_ID; parameter: string }
    | { command: Exclude<CmdValue, typeof CMD.MOVE | typeof CMD.SET_ID>; parameter?: undefined }
);
```

## Minimize Type Casting

**`as unknown as` (double cast) forbidden.** Fix type design with interfaces/generics.

**`as Type` (single cast)** — depends on data source:

- **Allowed** for internal structured data: hardware comm data parsed by same-codebase drivers, fixed-structure event payloads (open-protocol, ROS), narrowing already-typed function returns. Define interface and cast with `as InterfaceName`.
- **Require type guard or Zod** for untrusted external data: REST API responses, user input, external WebSocket messages, parsed JSON files. **Get user approval before writing new type guards** — don't over-engineer for internal hardware data.

**`undefined!` exception**: Allowed only in `dispose()` for forcing GC reference release.

**Local variable to eliminate `as`**: After type guard, if `as` is still needed (e.g. array index access), assign to local variable first — TS narrows it automatically.

## Honest Nullability + Guard Narrowing

Declare values that can be absent at runtime as optional/nullable, then narrow with guards that preserve valid falsy values. Do not declare them required and force them into place with casts.

## Code Line Length

Max **120 characters** per line. When breaking multi-item imports/exports across lines, put **one item per line**.

## Generics

When a base class/common module handles **different data structures per subclass/consumer**, use generics. Don't use `Record<string, unknown>`, `any`, or casts. Review existing `any`/`Record<string, unknown>`/casts during conversion for generic replacement.

**Generic classes**: Design common base with generics so subclasses specify concrete types. Callers shouldn't need to specify types manually each time.

## Generic Variance — Plan-Time Check

Map every use of each generic parameter through properties, callback parameters, callback returns, and nested types before changing shared signatures. Pure outputs are usually covariant; function-valued inputs under strictFunctionTypes are contravariant; mixed input/output usage can be invariant. Method parameters have bivariant exceptions, so syntax and compiler options matter. An input occurrence alone does not prove invariance.

Use minimal consumer/provider examples with the project's compiler settings to verify the actual assignment directions. Record which narrow-to-wide and wide-to-narrow assignments pass. A nested callback such as `Step<T> { func: (value: T) => void }` propagates an input position; inspect the complete container before classifying it.

Prefer a design that expresses the actual input/output contract. Consider restructuring data flow or placing a generic at the method boundary when semantically correct. A boundary cast is a last resort requiring justification and authorization, never a substitute for the compiler check.

## Common Interfaces

When multiple classes share the same methods, define a common interface with `implements`. Eliminates casts in factories/containers.

## any / unknown Rules

**`any` — Forbidden.** No exceptions.

**`unknown` — External boundaries only, requires user approval.** Before using `unknown`:
1. Trace actual call/data flow to find concrete type
2. Only if truly impossible, explain with justification and get approval
3. Never write `unknown` without approval

External boundaries: hardware raw data, WebSocket messages, JSON.parse results. Internal code (function params, return values, callbacks) must use concrete types.

## `Record<string, unknown>` Minimization

It's a variant of `unknown`. Before using, check: (1) trace actual fields, (2) define interface if known, (3) use recursive types for nested structures, (4) for library options, define known fields + `[key: string]: unknown` for extensibility.

**Allowed**: external API metadata, undocumented library options, generic constraints (`TTags extends Record<string, unknown>`).

## Data vs Policy Separation

Distinguish **data fields** (identifiers, payload — what the entity carries) from **policy fields** (cross-cutting behavior flags — how the entity should be handled). Place policy as dedicated top-level fields at the same level as other policy fields, not inside `metadata` or generic data containers.

```ts
interface Task<TMetadata> {
    code: string;
    inputEnable?: InputEnable;     // policy: user-input behavior
    cancelOnTimeout?: boolean;     // policy: cancel behavior (correct: top-level, peer of inputEnable)
    metadata?: TMetadata;          // data: orderId, customerId — identifiers/payload
}
```

Anti-pattern: stuffing policy flags into `metadata` ("metadata bloat"). Policy and data have different responsibilities; mixing them violates SRP and obscures intent. When a new cross-cutting policy emerges, add a peer field next to existing policy fields, never widen `metadata`.

## Index Signature Removal

Before removing `[key: string]: T` from an interface, verify **both**:

1. **No dynamic key access** in consumers (`obj[anyKey]`, `Object.keys(obj).forEach(...)`)
2. **No structural-compat consumer** — no caller accepts the type as `Record<string, T>` / `{ [k: string]: T }`, and no field passes it to a parameter of such a type

An interface without an explicit index signature is NOT assignable to `Record<string, T>` even when all field types match — this is a TS structural-typing limitation. Skipping #2 produces TS2345 "Index signature for type X is missing" at consumer call sites after removal. The index sig may *look* dead by access pattern but be load-bearing for structural compat.

## External Library `.d.ts` Declarations

For libraries without `@types/`: methods accepting/returning "anything" should use `unknown`, not `Record<string, unknown>`. The latter forces downstream code to add `[key: string]: unknown` index signatures, causing type pollution.

## Root Cause for Type Errors

Never add `[key: string]: unknown` or `as` casts to **dodge** type errors. When errors cascade (A fix → B error → B fix → C error), find the **cascade start point** and fix that declaration. Multiple places needing index signatures/casts = signal that root cause is elsewhere.

## No Type Suppression Comments

Never use `@ts-expect-error`, `@ts-ignore`, `eslint-disable`. Fix the actual type error.

## No `Function` Type

Define concrete function signatures instead.

## interface vs type

**Object shapes → `interface`**. Unions/intersections/utility types → **`type`**.

## Type/Interface Section — No Blank Lines Between

Type and interface declarations form one section. No blank lines between them. One blank line only after the entire section ends (before const).

## Extract Long Inline Types

When inline types (function types, object types, unions) in parameters/returns/properties get long, extract to `type` alias or `interface`.

## No Repeated Inline Types

When the same type expression (object shape, union, intersection) appears in 2+ places — parameters, return types, `as` casts, local variables — extract to a named type.

- **Object shapes** → `interface` in the provider module
- **Unions/intersections** → `type` alias in the file where constituent types converge; export only if multiple files need it
- Owner: the class/module that produces or stores the data (provider principle)
- Violation signal: identical union repeated in multiple signatures, or inline `as { field: Type }` cast

## No enum — Use const Object

Use `as const` objects with derived types instead of TypeScript `enum`.

```ts
const STATUS = { ACTIVE: 'active', PAUSED: 'paused' } as const;
type Status = (typeof STATUS)[keyof typeof STATUS];
```

## Function Style

- **Class instance methods**: arrow functions (`=`) for safe `this` binding
- **Class static methods**: regular method syntax (`static foo() {}`) — `this` binding is irrelevant for static, arrow form adds no value
- **Module-level utilities**: function declarations

## Initial State / Default Value Pattern

For class instance fields initialized to a fixed default value (e.g. status objects, config defaults), prefer **module-level `const` + spread** over static factory method.

```typescript
// ✓ Preferred
const INITIAL_STATUS: Status = { a: 0, b: 0, c: 0 };

class Foo {
    private _status: Status = { ...INITIAL_STATUS };
    reset = (): void => { this._status = { ...INITIAL_STATUS }; };
}

// ✗ Avoid (verbose, class-name repetition)
class Foo {
    private static _createInitial(): Status { return { a: 0, ... }; }
    private _status: Status = Foo._createInitial();
}
```

**Why:** Module-level const exposes the default shape at the top of the file, eliminates `ClassName.method()` repetition, and matches standard patterns (React initial state, Redux initial state). Use a function instead when the default depends on runtime values or generics.

## null vs undefined

Default to **`undefined`** (compatible with optional params `param?: Type`). Use `null` only for explicit "intentionally empty" (e.g. API response with no data).

## Type File Location

Co-locate types near their module: `types/` folder with `{module}.types.ts`.
- Module-shared types → module's `types/` folder
- Cross-module shared types → a shared types file (e.g. `types/shared.ts`)
- File-internal types → inline at file top

## Definition Ownership in TypeScript

Follow `code-style` "Definition Ownership". When the provider's definition lacks fields, extend it (`extends`, `&`, optional fields) instead of redefining it. For an unconverted JS module, define a temporary interface in the consumer with `// TODO: [module] replace with import after TS conversion`.

## Named Alias for Complex Type Constraints

When `extends` condition in conditional types exceeds one line or same structure repeats 2+ times, extract to a named type alias.

## Conditional Types for Input Shape Detection

Type utilities handling multiple input shapes should use conditional types for automatic detection with a single entry point (like Zod's `z.infer<>`, `Awaited<T>`, `ReturnType<T>`).

## Explicit Return Types

Always specify function/method return types. Don't rely on inference.
