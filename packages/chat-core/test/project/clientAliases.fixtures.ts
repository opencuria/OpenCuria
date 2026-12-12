import ts from "typescript";
import {
  ASSIGNMENTS,
  type MemberAccess,
  boundNames,
  hasModifier,
  isExported,
  isMemberAccess,
  parse,
  readLiteral,
  unwrap,
  valueSources,
} from "./clientBoundaries.fixtures";

/**
 * How clientBoundaries.test.ts finds exported aliases of chat-core in a
 * client module (clientBoundaries.fixtures.ts reads the sources).
 */
const CORE_MODULE = /^@opencuria\/chat-core(?:\/|$)/;

function entityRoot(name: ts.EntityName): string {
  return ts.isIdentifier(name) ? name.text : entityRoot(name.left);
}

/** The module path of a chat-core module specifier. */
function coreModule(node: ts.Node | undefined): string | undefined {
  return node !== undefined &&
    ts.isStringLiteralLike(node) &&
    CORE_MODULE.test(node.text)
    ? node.text
    : undefined;
}

/** Chat-core binding names: local name -> the chat-core import it reads. */
type Bindings = ReadonlyMap<string, string>;

/**
 * What a member read exposes: the literal's member it reads (`{ a: x }.a`),
 * else everything its object exposes (`core.a`, `{ ...core }.a`).
 */
function memberExposed(access: MemberAccess, bindings: Bindings): string[] {
  const member = readLiteral(access);
  if (member === undefined) return exposed(access.expression, bindings);
  return ts.isMethodDeclaration(member) ? [] : exposed(member, bindings);
}

/**
 * The chat-core imports a value reads without a call (`a`, `core.a`,
 * `core["a"]`, a member of a literal holding them) or the chat-core module
 * it loads (`import("...")`, `require("...")`).
 */
function coreRoots(node: ts.Expression, bindings: Bindings): string[] {
  const value = unwrap(node);
  if (isMemberAccess(value)) return memberExposed(value, bindings);
  const root = ts.isIdentifier(value)
    ? bindings.get(value.text)
    : loadedModule(value);
  return root === undefined ? [] : [root];
}

/** The chat-core module `import("...")` or `require("...")` loads. */
function loadedModule(value: ts.Expression): string | undefined {
  if (!ts.isCallExpression(value)) return undefined;
  const loads =
    value.expression.kind === ts.SyntaxKind.ImportKeyword ||
    (ts.isIdentifier(value.expression) && value.expression.text === "require");
  return loads ? coreModule(value.arguments[0]) : undefined;
}

/**
 * The chat-core imports a value exposes: read directly, or held by an
 * object, array or class it builds. Methods and accessors run code.
 */
function exposed(node: ts.Expression, bindings: Bindings): string[] {
  return valueSources(node).flatMap((value) => {
    if (ts.isObjectLiteralExpression(value)) {
      return value.properties.flatMap((property) =>
        propertyExposed(property, bindings),
      );
    }
    if (ts.isArrayLiteralExpression(value)) {
      return value.elements.flatMap((element) =>
        exposed(
          ts.isSpreadElement(element) ? element.expression : element,
          bindings,
        ),
      );
    }
    if (ts.isClassExpression(value)) return classExposed(value, bindings);
    return coreRoots(value, bindings);
  });
}

function propertyExposed(
  property: ts.ObjectLiteralElementLike,
  bindings: Bindings,
): string[] {
  if (ts.isPropertyAssignment(property)) {
    return exposed(property.initializer, bindings);
  }
  if (ts.isShorthandPropertyAssignment(property)) {
    return exposed(property.name, bindings);
  }
  return ts.isSpreadAssignment(property)
    ? exposed(property.expression, bindings)
    : [];
}

/** What a class holds in its (static or instance) property initializers. */
function classExposed(
  node: ts.ClassLikeDeclaration,
  bindings: Bindings,
): string[] {
  return node.members.flatMap((member) =>
    ts.isPropertyDeclaration(member) && member.initializer !== undefined
      ? exposed(member.initializer, bindings)
      : [],
  );
}

/** `import name = require("@opencuria/chat-core/...")`: the name. */
function requiredName(statement: ts.ImportEqualsDeclaration): string[] {
  const reference = statement.moduleReference;
  return ts.isExternalModuleReference(reference) &&
    coreModule(reference.expression) !== undefined
    ? [statement.name.text]
    : [];
}

/** Local names of a chat-core import (default, named, namespace, `= require`). */
function importedNames(statement: ts.Statement): string[] {
  if (ts.isImportEqualsDeclaration(statement)) {
    return requiredName(statement);
  }
  if (
    !ts.isImportDeclaration(statement) ||
    coreModule(statement.moduleSpecifier) === undefined
  ) {
    return [];
  }
  const clause = statement.importClause;
  const named = clause?.namedBindings;
  const names = clause?.name === undefined ? [] : [clause.name.text];
  if (named === undefined) return names;
  return ts.isNamespaceImport(named)
    ? [...names, named.name.text]
    : [...names, ...named.elements.map((element) => element.name.text)];
}

/** Binds the names a module-level declaration aliases a chat-core import to. */
function bindAliases(
  [names, value]: GivenValue,
  bindings: Map<string, string>,
): void {
  const [root] = value === undefined ? [] : exposed(value, bindings);
  if (root === undefined) return;
  for (const name of names) {
    if (!bindings.has(name)) bindings.set(name, root);
  }
}

/** Names and the value a statement or an assignment gives them. */
type GivenValue = readonly [names: string[], value: ts.Expression | undefined];

/** The defaults a binding pattern gives its names (`{ a = core.a } = x`). */
function bindingDefaults(name: ts.BindingName): GivenValue[] {
  if (ts.isIdentifier(name)) return [];
  const elements: readonly ts.ArrayBindingElement[] = name.elements;
  return elements.flatMap((element) =>
    ts.isBindingElement(element)
      ? [
          ...(element.initializer === undefined
            ? []
            : [[boundNames(element.name), element.initializer] as const]),
          ...bindingDefaults(element.name),
        ]
      : [],
  );
}

/** The name a member chain starts from: `rows` of `rows.format`. */
function targetRoot(node: ts.Expression): string | undefined {
  const target = unwrap(node);
  if (ts.isIdentifier(target)) return target.text;
  return isMemberAccess(target) ? targetRoot(target.expression) : undefined;
}

/**
 * The names an assignment target gives `value`: a name, the name a member
 * chain starts from (`rows.format = core.a` makes `rows` hold it), every name
 * of a destructuring pattern (`[a] = [core.a]`, `({ k: a } = core)`) and its
 * defaults (`[a = core.a] = []`).
 */
function assignedTo(target: ts.Expression, value: ts.Expression): GivenValue[] {
  const node = unwrap(target);
  if (ts.isArrayLiteralExpression(node)) {
    return node.elements.flatMap((element) =>
      assignedTo(
        ts.isSpreadElement(element) ? element.expression : element,
        value,
      ),
    );
  }
  if (ts.isObjectLiteralExpression(node)) {
    return node.properties.flatMap((property) =>
      propertyAssignedTo(property, value),
    );
  }
  if (
    ts.isBinaryExpression(node) &&
    node.operatorToken.kind === ts.SyntaxKind.EqualsToken
  ) {
    return [
      ...assignedTo(node.left, value),
      ...assignedTo(node.left, node.right),
    ];
  }
  const root = targetRoot(node);
  return root === undefined ? [] : [[[root], value]];
}

function propertyAssignedTo(
  property: ts.ObjectLiteralElementLike,
  value: ts.Expression,
): GivenValue[] {
  if (ts.isPropertyAssignment(property)) {
    return assignedTo(property.initializer, value);
  }
  if (ts.isShorthandPropertyAssignment(property)) {
    const names = [property.name.text];
    const fallback = property.objectAssignmentInitializer;
    const given: GivenValue[] = [[names, value]];
    return fallback === undefined ? given : [...given, [names, fallback]];
  }
  return ts.isSpreadAssignment(property)
    ? assignedTo(property.expression, value)
    : [];
}

/**
 * What a module gives its names: module-level declarations (with their
 * pattern defaults), and assignments at any depth (`exported = core.a` in an
 * init function, `exported.member = core.a`, `[exported] = [core.a]`).
 */
function givenValues(files: readonly ts.SourceFile[]): GivenValue[] {
  const given: GivenValue[] = files.flatMap((file) =>
    file.statements.flatMap((statement) =>
      ts.isVariableStatement(statement)
        ? statement.declarationList.declarations.flatMap(
            (declarator): GivenValue[] => [
              [boundNames(declarator.name), declarator.initializer],
              ...bindingDefaults(declarator.name),
            ],
          )
        : [],
    ),
  );
  const visit = (node: ts.Node): void => {
    if (
      ts.isBinaryExpression(node) &&
      ASSIGNMENTS.has(node.operatorToken.kind)
    ) {
      given.push(...assignedTo(node.left, node.right));
    }
    ts.forEachChild(node, visit);
  };
  for (const file of files) visit(file);
  return given;
}

/** A module's chat-core imports and the module-level names that alias them. */
function coreBindings(files: readonly ts.SourceFile[]): Bindings {
  const statements = files.flatMap((file) => [...file.statements]);
  const bindings = new Map(
    statements.flatMap(importedNames).map((name) => [name, name]),
  );
  const given = givenValues(files);
  let known = -1;
  while (known !== bindings.size) {
    known = bindings.size;
    for (const value of given) bindAliases(value, bindings);
  }
  return bindings;
}

/** An exported name and the chat-core import (or module) it aliases. */
type Alias = readonly [exported: string, root: string];

function variableAliases(statement: ts.Statement, bindings: Bindings): Alias[] {
  if (!ts.isVariableStatement(statement)) return [];
  return statement.declarationList.declarations.flatMap((declarator) => {
    const roots =
      declarator.initializer === undefined
        ? []
        : exposed(declarator.initializer, bindings);
    const names = boundNames(declarator.name);
    const assigned = names.flatMap((name): Alias[] => {
      const root = bindings.get(name);
      return root === undefined ? [] : [[name, root]];
    });
    return [
      ...roots.flatMap((root) => names.map((name): Alias => [name, root])),
      ...assigned,
    ];
  });
}

/** An exported class, and one a name given a chat-core value holds (`C.f = a`). */
function classAliases(statement: ts.Statement, bindings: Bindings): Alias[] {
  if (!ts.isClassDeclaration(statement)) return [];
  const name = statement.name?.text ?? "default";
  const assigned = bindings.get(name);
  return [
    ...classExposed(statement, bindings),
    ...(assigned === undefined ? [] : [assigned]),
  ].map((root): Alias => [name, root]);
}

/** An exported function a chat-core value was assigned to (`f.format = a`). */
function functionAliases(statement: ts.Statement, bindings: Bindings): Alias[] {
  if (!ts.isFunctionDeclaration(statement) || statement.name === undefined) {
    return [];
  }
  const root = bindings.get(statement.name.text);
  return root === undefined ? [] : [[statement.name.text, root]];
}

/** `type U = T`, `type U = core.T` (type arguments make a new type). */
function typeAliasRoot(
  type: ts.TypeNode,
  bindings: Bindings,
): string | undefined {
  if (ts.isParenthesizedTypeNode(type))
    return typeAliasRoot(type.type, bindings);
  return ts.isTypeReferenceNode(type) && type.typeArguments === undefined
    ? bindings.get(entityRoot(type.typeName))
    : undefined;
}

function typeAliases(statement: ts.Statement, bindings: Bindings): Alias[] {
  if (!ts.isTypeAliasDeclaration(statement)) return [];
  const root = typeAliasRoot(statement.type, bindings);
  return root === undefined ? [] : [[statement.name.text, root]];
}

/** `export import name = core.name` and `export import name = require(...)`. */
function importEqualsAliases(
  statement: ts.Statement,
  bindings: Bindings,
): Alias[] {
  if (!ts.isImportEqualsDeclaration(statement)) return [];
  const reference = statement.moduleReference;
  const root = ts.isExternalModuleReference(reference)
    ? coreModule(reference.expression)
    : bindings.get(entityRoot(reference));
  return root === undefined ? [] : [[statement.name.text, root]];
}

/** `export namespace N { export const a = core.a }`; ambient blocks hold no values. */
function namespaceAliases(
  statement: ts.Statement,
  bindings: Bindings,
): Alias[] {
  if (!ts.isModuleDeclaration(statement)) return [];
  const body = statement.body;
  if (
    hasModifier(statement, ts.SyntaxKind.DeclareKeyword) ||
    body === undefined ||
    !ts.isModuleBlock(body)
  ) {
    return [];
  }
  const prefix = statement.name.text;
  return body.statements
    .flatMap((inner) => statementAliases(inner, bindings))
    .map(([name, root]): Alias => [`${prefix}.${name}`, root]);
}

const DECLARATION_ALIASES = [
  variableAliases,
  classAliases,
  functionAliases,
  typeAliases,
  importEqualsAliases,
  namespaceAliases,
];

/** `export { a as b }` of a chat-core import or an alias of one. */
function localExportAliases(
  node: ts.ExportDeclaration,
  bindings: Bindings,
): Alias[] {
  const clause = node.exportClause;
  if (clause === undefined || !ts.isNamedExports(clause)) return [];
  return clause.elements.flatMap((element): Alias[] => {
    const root = bindings.get((element.propertyName ?? element.name).text);
    return root === undefined ? [] : [[element.name.text, root]];
  });
}

/** `export ... from "@opencuria/chat-core/..."` in every form. */
function reExportAliases(node: ts.ExportDeclaration): Alias[] {
  const module = coreModule(node.moduleSpecifier);
  const clause = node.exportClause;
  if (module === undefined) return [];
  if (clause === undefined) return [["*", module]];
  if (ts.isNamespaceExport(clause)) return [[clause.name.text, module]];
  return clause.elements.map(
    (element): Alias => [
      element.name.text,
      (element.propertyName ?? element.name).text,
    ],
  );
}

/** The aliases a module-level statement exports, in every export form. */
function statementAliases(
  statement: ts.Statement,
  bindings: Bindings,
): Alias[] {
  if (ts.isExportAssignment(statement)) {
    const name = statement.isExportEquals === true ? "export=" : "default";
    return exposed(statement.expression, bindings).map(
      (root): Alias => [name, root],
    );
  }
  if (ts.isExportDeclaration(statement)) {
    return statement.moduleSpecifier === undefined
      ? localExportAliases(statement, bindings)
      : reExportAliases(statement);
  }
  return isExported(statement)
    ? DECLARATION_ALIASES.flatMap((aliases) => aliases(statement, bindings))
    : [];
}

/** Exported aliases of chat-core, as `<chat-core import> as <exported name>`. */
export function aliasesOf(files: readonly ts.SourceFile[]): string[] {
  const bindings = coreBindings(files);
  const aliases = files.flatMap((file) =>
    file.statements.flatMap((statement) =>
      statementAliases(statement, bindings),
    ),
  );
  return [...new Set(aliases.map(([name, root]) => `${root} as ${name}`))];
}

export function coreAliases(path: string, text: string): string[] {
  return aliasesOf(parse(path, text));
}
