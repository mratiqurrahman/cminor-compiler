from dataclasses import dataclass
from . import ast_nodes as A
from .diagnostics import CompilerError, Diagnostic

@dataclass
class Symbol:
    identifier: str
    name: str
    kind: str
    location: object
    scope_path: str
    type_name: str
    parameter_count: int | None = None

@dataclass
class FunctionInfo:
    name: str
    return_type: str
    parameter_count: int
    declaration_location: object
    defined: bool = False
    definition: object | None = None
    symbol: Symbol | None = None

@dataclass
class ExprInfo:
    type_name: str
    lvalue: bool = False
    symbol: Symbol | None = None

class SemanticAnalyzer:
    def __init__(self):
        self.visible_functions = {}
        self.all_functions = {}
        self.scopes = []
        self.symbols = []
        self.node_symbols = {}
        self.expr_info = {}
        self.references = []
        self.current_function = None
        self.loop_depth = 0
        self.next_symbol = 0
        self.function_definitions = 0

    def fail(self, code, message, node, related=None, related_message=None):
        raise CompilerError(Diagnostic(code, message, node.location, "error", related, related_message))

    def signature(self, function):
        return function.return_type, len(function.parameters)

    def _new_symbol(self, name, kind, location, scope_path, type_name, parameter_count=None):
        ident = f"s{self.next_symbol}"
        self.next_symbol += 1
        symbol = Symbol(ident, name, kind, location, scope_path, type_name, parameter_count)
        self.symbols.append(symbol)
        return symbol

    def _register_function(self, node):
        name = node.name
        result, count = self.signature(node)
        if count > 6:
            self.fail("UNSUPPORTED_FEATURE", "functions may have at most six parameters", node)
        existing = self.all_functions.get(name)
        if existing and (existing.return_type != result or existing.parameter_count != count):
            self.fail("TYPE_ERROR", f"conflicting declaration of function {name!r}", node, existing.declaration_location, "previous declaration is here")
        if existing is None:
            symbol = self._new_symbol(name, "function", node.location, "file", f"{result}({count} int)", count)
            existing = FunctionInfo(name, result, count, node.location, False, None, symbol)
            self.all_functions[name] = existing
        self.visible_functions[name] = existing
        if name == "main" and (result != "int" or count != 0):
            self.fail("TYPE_ERROR", "main must have exactly the signature int main(void)", node)
        if node.is_definition:
            if existing.defined:
                self.fail("NAME_ERROR", f"function {name!r} has more than one definition", node, existing.definition.location, "previous definition is here")
            existing.defined = True
            existing.definition = node
            self.function_definitions += 1
            if self.function_definitions > 32:
                self.fail("LIMIT_ERROR", "source exceeds the 32-function definition limit", node)

    def analyze(self, program):
        for external in program.externals:
            self._register_function(external)
            if external.is_definition:
                self._analyze_function(external)
        if self.function_definitions > 32:
            self.fail("LIMIT_ERROR", "source exceeds the 32-function limit", program)
        main = self.all_functions.get("main")
        if main is None or not main.defined:
            self.fail("NAME_ERROR", "exactly one definition int main(void) is required", program)
        for info in self.all_functions.values():
            if not info.defined:
                self.fail("NAME_ERROR", f"function {info.name!r} is declared but has no definition", program, info.declaration_location, "unresolved function declaration")
        return self

    def _push_scope(self, label):
        parent = self.scopes[-1]["path"] if self.scopes else ""
        path = f"{parent}/{label}" if parent else label
        scope = {"path": path, "entries": {}, "local_count": 0}
        self.scopes.append(scope)
        return scope

    def _pop_scope(self):
        self.scopes.pop()

    def _lookup_variable(self, name):
        for scope in reversed(self.scopes):
            if name in scope["entries"]:
                return scope["entries"][name]
        return None

    def _declare_variable(self, name, location, type_name, kind):
        scope = self.scopes[-1]
        if name in scope["entries"]:
            previous = scope["entries"][name]
            self.fail("NAME_ERROR", f"duplicate declaration of {name!r} in the same scope", type("N", (), {"location": location})(), previous.location, "previous declaration is here")
        if kind == "local":
            scope["local_count"] += 1
            if scope["local_count"] > 64:
                self.fail("LIMIT_ERROR", "a block may contain at most 64 local declarations", type("N", (), {"location": location})())
        symbol = self._new_symbol(name, kind, location, scope["path"], type_name)
        scope["entries"][name] = symbol
        return symbol

    def _analyze_function(self, function):
        self.current_function = self.all_functions[function.name]
        self.loop_depth = 0
        self._push_scope(f"function:{function.name}")
        for parameter in function.parameters:
            symbol = self._declare_variable(parameter.name, parameter.location, "int", "parameter")
            self.node_symbols[id(parameter)] = symbol
        self._analyze_block(function.body, create_scope=False)
        if function.return_type == "int":
            if not function.body.items or not isinstance(function.body.items[-1], A.ReturnStmt) or function.body.items[-1].expression is None:
                self.fail("RETURN_ERROR", f"int function {function.name!r} must end with a top-level return expression", function.body)
        self._pop_scope()
        self.current_function = None

    def _analyze_block(self, block, create_scope=True):
        if create_scope:
            self._push_scope("block")
        for item in block.items:
            if isinstance(item, A.VarDecl):
                self._analyze_var_decl(item)
            else:
                self._analyze_statement(item)
        if create_scope:
            self._pop_scope()

    def _analyze_var_decl(self, declaration):
        symbol = self._declare_variable(declaration.name, declaration.location, "int", "local")
        self.node_symbols[id(declaration)] = symbol
        if declaration.initializer is not None:
            info = self._analyze_expression(declaration.initializer)
            if info.type_name != "int":
                self.fail("TYPE_ERROR", "a local initializer must have type int", declaration.initializer)

    def _analyze_statement(self, statement):
        if isinstance(statement, A.Block):
            self._analyze_block(statement, True)
            return
        if isinstance(statement, A.ExprStmt):
            if statement.expression is not None:
                self._analyze_expression(statement.expression)
            return
        if isinstance(statement, A.IfStmt):
            self._require_int(statement.condition, "if condition")
            self._analyze_statement(statement.then_branch)
            if statement.else_branch is not None:
                self._analyze_statement(statement.else_branch)
            return
        if isinstance(statement, A.WhileStmt):
            self._require_int(statement.condition, "while condition")
            self.loop_depth += 1
            self._analyze_statement(statement.body)
            self.loop_depth -= 1
            return
        if isinstance(statement, A.ForStmt):
            self._push_scope("for")
            if isinstance(statement.initializer, A.VarDecl):
                self._analyze_var_decl(statement.initializer)
            elif statement.initializer is not None:
                self._analyze_expression(statement.initializer)
            if statement.condition is not None:
                self._require_int(statement.condition, "for condition")
            if statement.update is not None:
                self._analyze_expression(statement.update)
            self.loop_depth += 1
            self._analyze_statement(statement.body)
            self.loop_depth -= 1
            self._pop_scope()
            return
        if isinstance(statement, A.BreakStmt):
            if self.loop_depth == 0:
                self.fail("CONTROL_FLOW_ERROR", "break is only valid inside a loop", statement)
            return
        if isinstance(statement, A.ContinueStmt):
            if self.loop_depth == 0:
                self.fail("CONTROL_FLOW_ERROR", "continue is only valid inside a loop", statement)
            return
        if isinstance(statement, A.ReturnStmt):
            expected = self.current_function.return_type
            if expected == "int":
                if statement.expression is None:
                    self.fail("RETURN_ERROR", "int functions must return an int expression", statement)
                self._require_int(statement.expression, "return expression")
            else:
                if statement.expression is not None:
                    self.fail("RETURN_ERROR", "void functions must use 'return;' without an expression", statement)
            return
        self.fail("SYNTAX_ERROR", "unknown statement node", statement)

    def _require_int(self, expression, context):
        info = self._analyze_expression(expression)
        if info.type_name != "int":
            self.fail("TYPE_ERROR", f"{context} must have type int", expression)
        return info

    def _analyze_expression(self, expression):
        if isinstance(expression, A.IntLiteral):
            info = ExprInfo("int")
        elif isinstance(expression, A.Identifier):
            symbol = self._lookup_variable(expression.name)
            if symbol is None:
                if expression.name in self.visible_functions:
                    self.fail("TYPE_ERROR", f"function {expression.name!r} cannot be used as a variable", expression)
                self.fail("NAME_ERROR", f"undeclared identifier {expression.name!r}", expression)
            info = ExprInfo("int", True, symbol)
            self.node_symbols[id(expression)] = symbol
            self.references.append((expression.location, symbol.identifier, "read"))
        elif isinstance(expression, A.Parenthesized):
            inner = self._analyze_expression(expression.expression)
            info = ExprInfo(inner.type_name, inner.lvalue, inner.symbol)
        elif isinstance(expression, A.Unary):
            operand = self._require_int(expression.operand, "unary operand")
            info = ExprInfo("int")
        elif isinstance(expression, A.Binary):
            chain = []
            current = expression
            while isinstance(current, A.Binary):
                chain.append(current)
                current = current.left

            self._require_int(current, "left operand")
            for node in reversed(chain):
                self._require_int(node.right, "right operand")
                self.expr_info[id(node)] = ExprInfo("int")

            info = ExprInfo("int")
        elif isinstance(expression, A.Assignment):
            left = self._analyze_expression(expression.left)
            if not isinstance(self._strip_parens(expression.left), A.Identifier) or not left.lvalue or left.symbol is None:
                self.fail("TYPE_ERROR", "the left operand of assignment must be a modifiable int identifier", expression.left)
            self._require_int(expression.right, "assignment value")
            self.references.append((expression.left.location, left.symbol.identifier, "write"))
            info = ExprInfo("int")
        elif isinstance(expression, A.Call):
            local = self._lookup_variable(expression.name)
            if local is not None:
                self.fail("CALL_ERROR", f"{expression.name!r} names a local variable, not a function", expression)
            function = self.visible_functions.get(expression.name)
            if function is None:
                self.fail("NAME_ERROR", f"function {expression.name!r} is not declared before this call", expression)
            if len(expression.arguments) != function.parameter_count:
                self.fail("CALL_ERROR", f"function {expression.name!r} expects {function.parameter_count} arguments but received {len(expression.arguments)}", expression, function.declaration_location, "function declaration is here")
            for argument in expression.arguments:
                self._require_int(argument, "function argument")
            info = ExprInfo(function.return_type)
            self.node_symbols[id(expression)] = function.symbol
            self.references.append((expression.location, function.symbol.identifier, "call"))
        else:
            self.fail("TYPE_ERROR", "unknown expression node", expression)
        self.expr_info[id(expression)] = info
        return info

    def _strip_parens(self, expression):
        while isinstance(expression, A.Parenthesized):
            expression = expression.expression
        return expression

    def dump_symbols(self):
        lines = ["SYMBOLS"]
        for name, info in self.all_functions.items():
            symbol = info.symbol
            loc = symbol.location
            lines.append(f"{symbol.identifier} function file {info.return_type}({info.parameter_count} int) {name} defined={'yes' if info.defined else 'no'} at {loc.path}:{loc.line}:{loc.column}")
        for symbol in self.symbols:
            if symbol.kind != "function":
                loc = symbol.location
                lines.append(f"{symbol.identifier} {symbol.kind} {symbol.type_name} {symbol.name} scope={symbol.scope_path} at {loc.path}:{loc.line}:{loc.column}")
        lines.append("RESOLUTIONS")
        for location, ident, operation in self.references:
            lines.append(f"{location.path}:{location.line}:{location.column} {operation} -> {ident}")
        return "\n".join(lines) + "\n"
