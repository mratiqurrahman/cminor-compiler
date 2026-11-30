from dataclasses import dataclass, field
from . import ast_nodes as A

@dataclass
class FunctionIR:
    name: str
    return_type: str
    parameters: list
    variables: list
    instructions: list = field(default_factory=list)

@dataclass
class ModuleIR:
    functions: list

class IRLowerer:
    def __init__(self, semantics):
        self.semantics = semantics
        self.functions = []
        self.instructions = None
        self.temp_index = 0
        self.label_index = 0
        self.loop_stack = []
        self.current_function = None
        self.block_terminated = False

    def temp(self):
        name = f"t{self.temp_index}"
        self.temp_index += 1
        return name

    def label(self):
        name = f"L{self.label_index}"
        self.label_index += 1
        return name

    def emit(self, *instruction):
        self.instructions.append(tuple(instruction))
        if instruction[0] == "label":
            self.block_terminated = False
        elif instruction[0] in ("jump", "branch", "return", "return_void"):
            self.block_terminated = True

    def lower(self, program):
        for external in program.externals:
            if external.is_definition:
                self.lower_function(external)
        return ModuleIR(self.functions)

    def lower_function(self, function):
        self.temp_index = 0
        self.label_index = 0
        self.loop_stack = []
        self.block_terminated = False
        scope_prefix = f"function:{function.name}"
        vars_for_function = [s for s in self.semantics.symbols if s.kind in ("local", "parameter") and (s.scope_path == scope_prefix or s.scope_path.startswith(scope_prefix + "/"))]
        params = [self.semantics.node_symbols[id(p)] for p in function.parameters]
        self.current_function = FunctionIR(function.name, function.return_type, params, vars_for_function, [])
        self.instructions = self.current_function.instructions
        for index, symbol in enumerate(params):
            self.emit("param", symbol.identifier, index)
        self.lower_block(function.body)
        self.functions.append(self.current_function)
        self.current_function = None
        self.instructions = None

    def lower_block(self, block):
        for item in block.items:
            if isinstance(item, A.VarDecl):
                symbol = self.semantics.node_symbols[id(item)]
                if item.initializer is not None:
                    value = self.lower_expression(item.initializer)
                    self.emit("store", symbol.identifier, value)
            else:
                self.lower_statement(item)

    def lower_statement(self, statement):
        if isinstance(statement, A.Block):
            self.lower_block(statement)
            return
        if isinstance(statement, A.ExprStmt):
            if statement.expression is not None:
                self.lower_expression(statement.expression)
            return
        if isinstance(statement, A.IfStmt):
            then_label = self.label()
            end_label = self.label()
            else_label = self.label() if statement.else_branch is not None else end_label
            condition = self.lower_expression(statement.condition)
            self.emit("branch", condition, then_label, else_label)
            self.emit("label", then_label)
            self.lower_statement(statement.then_branch)
            if not self.block_terminated:
                self.emit("jump", end_label)
            if statement.else_branch is not None:
                self.emit("label", else_label)
                self.lower_statement(statement.else_branch)
                if not self.block_terminated:
                    self.emit("jump", end_label)
            self.emit("label", end_label)
            return
        if isinstance(statement, A.WhileStmt):
            condition_label = self.label()
            body_label = self.label()
            end_label = self.label()
            self.emit("label", condition_label)
            condition = self.lower_expression(statement.condition)
            self.emit("branch", condition, body_label, end_label)
            self.emit("label", body_label)
            self.loop_stack.append((end_label, condition_label))
            self.lower_statement(statement.body)
            self.loop_stack.pop()
            if not self.block_terminated:
                self.emit("jump", condition_label)
            self.emit("label", end_label)
            return
        if isinstance(statement, A.ForStmt):
            if isinstance(statement.initializer, A.VarDecl):
                symbol = self.semantics.node_symbols[id(statement.initializer)]
                if statement.initializer.initializer is not None:
                    value = self.lower_expression(statement.initializer.initializer)
                    self.emit("store", symbol.identifier, value)
            elif statement.initializer is not None:
                self.lower_expression(statement.initializer)
            condition_label = self.label()
            body_label = self.label()
            update_label = self.label()
            end_label = self.label()
            self.emit("label", condition_label)
            if statement.condition is None:
                self.emit("jump", body_label)
            else:
                condition = self.lower_expression(statement.condition)
                self.emit("branch", condition, body_label, end_label)
            self.emit("label", body_label)
            self.loop_stack.append((end_label, update_label))
            self.lower_statement(statement.body)
            self.loop_stack.pop()
            if not self.block_terminated:
                self.emit("jump", update_label)
            self.emit("label", update_label)
            if statement.update is not None:
                self.lower_expression(statement.update)
            if not self.block_terminated:
                self.emit("jump", condition_label)
            self.emit("label", end_label)
            return
        if isinstance(statement, A.BreakStmt):
            self.emit("jump", self.loop_stack[-1][0])
            return
        if isinstance(statement, A.ContinueStmt):
            self.emit("jump", self.loop_stack[-1][1])
            return
        if isinstance(statement, A.ReturnStmt):
            if statement.expression is None:
                self.emit("return_void")
            else:
                self.emit("return", self.lower_expression(statement.expression))
            return

    def lower_expression(self, expression):
        if isinstance(expression, A.IntLiteral):
            target = self.temp()
            self.emit("const", target, expression.value)
            return target
        if isinstance(expression, A.Identifier):
            symbol = self.semantics.node_symbols[id(expression)]
            target = self.temp()
            self.emit("load", target, symbol.identifier)
            return target
        if isinstance(expression, A.Parenthesized):
            return self.lower_expression(expression.expression)
        if isinstance(expression, A.Unary):
            operand = self.lower_expression(expression.operand)
            target = self.temp()
            self.emit("unary", target, expression.operator, operand)
            return target
        if isinstance(expression, A.Assignment):
            value = self.lower_expression(expression.right)
            target_node = expression.left
            while isinstance(target_node, A.Parenthesized):
                target_node = target_node.expression
            symbol = self.semantics.node_symbols[id(target_node)]
            self.emit("store", symbol.identifier, value)
            return value
        if isinstance(expression, A.Binary):
            if expression.operator in ("&&", "||"):
                return self._lower_logical(expression)

            chain = []
            current = expression
            while isinstance(current, A.Binary) and current.operator not in ("&&", "||"):
                chain.append(current)
                current = current.left

            value = self.lower_expression(current)
            for node in reversed(chain):
                right = self.lower_expression(node.right)
                target = self.temp()
                self.emit("binary", target, node.operator, value, right)
                value = target
            return value
        if isinstance(expression, A.Call):
            arguments = [self.lower_expression(arg) for arg in expression.arguments]
            function = self.semantics.visible_functions.get(expression.name) or self.semantics.all_functions[expression.name]
            target = self.temp() if function.return_type == "int" else None
            self.emit("call", target, expression.name, arguments, function.return_type)
            return target
        raise RuntimeError("unhandled expression")

    def _lower_logical(self, expression):
        operator = expression.operator
        chain = []
        current = expression

        while isinstance(current, A.Binary) and current.operator == operator:
            chain.append(current)
            current = current.left

        operands = [current]
        operands.extend(node.right for node in reversed(chain))

        true_label = self.label()
        false_label = self.label()
        end_label = self.label()
        true_value = self.temp()
        false_value = self.temp()
        target = self.temp()

        for index, operand in enumerate(operands):
            value = self.lower_expression(operand)
            if index == len(operands) - 1:
                self.emit("branch", value, true_label, false_label)
                break

            rhs_label = self.label()
            if operator == "&&":
                self.emit("branch", value, rhs_label, false_label)
            else:
                self.emit("branch", value, true_label, rhs_label)
            self.emit("label", rhs_label)

        self.emit("label", true_label)
        self.emit("const", true_value, 1)
        self.emit("jump", end_label)
        self.emit("label", false_label)
        self.emit("const", false_value, 0)
        self.emit("jump", end_label)
        self.emit("label", end_label)
        self.emit("phi", target, true_value, true_label, false_value, false_label)
        return target

def dump_ir(module):
    lines = ["STUDENT IR"]
    for function in module.functions:
        params = ", ".join(f"{p.identifier}:{p.name}" for p in function.parameters)
        lines.append(f"function @{function.name}({params}) -> {function.return_type}")
        for instruction in function.instructions:
            op = instruction[0]
            if op == "param":
                lines.append(f"  param %{instruction[1]}, index {instruction[2]}")
            elif op == "const":
                lines.append(f"  %{instruction[1]} = const {instruction[2]}")
            elif op == "load":
                lines.append(f"  %{instruction[1]} = load %{instruction[2]}")
            elif op == "store":
                lines.append(f"  store %{instruction[2]} -> %{instruction[1]}")
            elif op == "unary":
                lines.append(f"  %{instruction[1]} = unary {instruction[2]} %{instruction[3]}")
            elif op == "binary":
                lines.append(f"  %{instruction[1]} = {instruction[2]} %{instruction[3]}, %{instruction[4]}")
            elif op == "phi":
                lines.append(f"  %{instruction[1]} = phi [%{instruction[2]}, {instruction[3]}], [%{instruction[4]}, {instruction[5]}]")
            elif op == "call":
                target, name, args, result = instruction[1:]
                prefix = f"%{target} = " if target else ""
                lines.append(f"  {prefix}call @{name}({', '.join('%' + a for a in args)}) -> {result}")
            elif op == "label":
                lines.append(f"{instruction[1]}:")
            elif op == "jump":
                lines.append(f"  jump {instruction[1]}")
            elif op == "branch":
                lines.append(f"  branch %{instruction[1]} ? {instruction[2]} : {instruction[3]}")
            elif op == "return":
                lines.append(f"  return %{instruction[1]}")
            elif op == "return_void":
                lines.append("  return void")
        lines.append("")
    return "\n".join(lines)
