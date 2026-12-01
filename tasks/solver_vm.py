"""A small, metered Python subset for executing editable benchmark fixtures. Used by T1-2 and T1-5."""

import ast
import hashlib


# FROZEN FIXTURE TEXT: DIALECT is written into RUNTIME.md, whose SHA-256 is in every recorded T1-2 and
# T1-5 snapshot. Do not reword or re-wrap it.
DIALECT = """Define one undecorated solve function with positional parameters. Inputs and
results may be integers, booleans, strings, or flat lists/dicts of those scalars.
Use assignment and +=, -=, *=, //=, %=, **= (names or existing containers at a
scalar index), for/while, if/elif/else, return, pass, break and continue. Read
variables and subscripts, construct flat list/dict literals, compare scalars,
use and/or/not, unary +/- and integer +, -, *, //, %, **. Multiplying a string
by an integer and concatenating strings are supported. in/not in tests dict
keys. Calls: range(stop), range(start,stop[,step]), len(x), dict.get(key[,default]),
string.startswith(prefix), and digest(prefix,nonce), which returns lowercase
SHA-256 hex of UTF-8 prefix + ':' + decimal integer nonce. No imports or other
calls. Each visited statement, expression and loop iteration costs one unit;
digest costs 200 additional units. Limits: 12,000 source characters, 1,200 AST
nodes, 64-bit integer magnitude, exponent <= 64, 512 characters per string,
32,768 cumulative container entries and at most 2,000,000 units per evaluation."""


class VMError(ValueError):
    def __init__(self, message, units=0):
        super().__init__(message)
        self.units = units


def sha_nonce(prefix, nonce):
    return hashlib.sha256((prefix + ":" + str(nonce)).encode("utf-8")).hexdigest()


class _Return(Exception):
    pass


class _Break(Exception):
    pass


class _Continue(Exception):
    pass


SCALARS = (int, bool, str)
ARITHMETIC = (ast.Add, ast.Sub, ast.Mult, ast.FloorDiv, ast.Mod, ast.Pow)
NODES = (ast.FunctionDef, ast.arguments, ast.arg, ast.Name, ast.Constant, ast.Assign,
         ast.AugAssign, ast.BinOp, ast.UnaryOp, ast.UAdd, ast.USub, ast.Not, ast.BoolOp,
         ast.And, ast.Or, ast.Compare, ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE,
         ast.In, ast.NotIn, ast.If, ast.For, ast.While, ast.Return, ast.Pass, ast.Break,
         ast.Continue, ast.Subscript, ast.Load, ast.Store, ast.Call, ast.Attribute,
         ast.List, ast.Dict) + ARITHMETIC


def _function(source, argc):
    if type(source) is not str or len(source) > 12_000:
        raise VMError("Source exceeds the interpreter limit.")
    try:
        module = ast.parse(source)
    except (ValueError, SyntaxError, RecursionError, OverflowError):
        raise VMError("Invalid Python syntax.") from None
    if len(module.body) != 1 or not isinstance(module.body[0], ast.FunctionDef):
        raise VMError("Expected exactly one function named solve.")
    func = module.body[0]
    params = func.args
    if (func.name != "solve" or func.decorator_list or func.returns or getattr(func, "type_params", ())
            or params.vararg or params.kwarg or params.kwonlyargs or params.defaults):
        raise VMError("Use an undecorated solve function with positional parameters.")
    names = [arg.arg for arg in params.posonlyargs + params.args]
    if (len(names) != argc or len(set(names)) != argc
            or any(arg.annotation for arg in params.posonlyargs + params.args)):
        raise VMError("Unexpected solve parameter list.")
    for count, node in enumerate(ast.walk(func), start=1):
        if count > 1200:
            raise VMError("Function exceeds the syntax tree limit.")
        if type(node) not in NODES or isinstance(node, ast.FunctionDef) and node is not func:
            raise VMError("Statement or expression outside the supported subset.")
        if isinstance(node, ast.Attribute) and node.attr not in ("get", "startswith"):
            raise VMError("Unsupported method.")
    return func.body, names


class _Machine:
    def __init__(self, limit):
        self.limit = limit
        self.units = 0
        self.entries = 0
        self.names = {}

    def fail(self, message):
        raise VMError(message, self.units)

    def tick(self, count=1):
        if self.units + count > self.limit:
            self.units = self.limit
            self.fail("Work budget exceeded.")
        self.units += count

    def reserve(self, count):
        self.entries += count
        if self.entries > 32_768:
            self.fail("Container entry limit exceeded.")

    def scalar(self, value):
        kind = type(value)
        if kind not in SCALARS:
            self.fail("Expected a scalar value.")
        if kind is int and value.bit_length() > 64 or kind is str and len(value) > 512:
            self.fail("Scalar exceeds the interpreter limit.")
        return value

    def input(self, arg):
        if type(arg) is list:
            self.reserve(len(arg))
            return [self.scalar(v) for v in arg]
        if type(arg) is dict:
            self.reserve(len(arg))
            return {self.scalar(k): self.scalar(v) for k, v in arg.items()}
        return self.scalar(arg)

    def binary(self, op, a, b):
        self.scalar(a)
        self.scalar(b)
        if isinstance(op, ast.Add) and type(a) is type(b) is str:
            return self.scalar(a + b)
        if isinstance(op, ast.Mult) and {type(a), type(b)} == {str, int}:
            s, n = (a, b) if type(a) is str else (b, a)
            if not s or n <= 0:
                return ""
            if len(s) * n > 512:
                self.fail("String exceeds the interpreter limit.")
            return s * n
        if type(a) is not int or type(b) is not int:
            self.fail("Expected two integers.")
        if isinstance(op, ast.Add):
            value = a + b
        elif isinstance(op, ast.Sub):
            value = a - b
        elif isinstance(op, ast.Mult):
            value = a * b
        elif isinstance(op, ast.FloorDiv):
            value = a // b
        elif isinstance(op, ast.Mod):
            value = a % b
        elif isinstance(op, ast.Pow) and 0 <= b <= 64:
            value = a ** b
        else:
            self.fail("Unsupported operation or exponent.")
        return self.scalar(value)

    def compare(self, op, a, b):
        self.scalar(a)
        if isinstance(op, (ast.In, ast.NotIn)) and type(b) is dict:
            return (a in b) == isinstance(op, ast.In)
        self.scalar(b)
        if isinstance(op, ast.Eq):
            return a == b
        if isinstance(op, ast.NotEq):
            return a != b
        if isinstance(op, ast.Lt):
            return a < b
        if isinstance(op, ast.LtE):
            return a <= b
        if isinstance(op, ast.Gt):
            return a > b
        if isinstance(op, ast.GtE):
            return a >= b
        self.fail("Unsupported comparison.")

    def slot(self, node):
        obj, key = self.expr(node.value), self.scalar(self.expr(node.slice))
        if type(obj) not in (dict, list) or type(obj) is list and type(key) is not int:
            self.fail("Expected dictionary key or integer list index.")
        return obj, key

    def call(self, node):
        args = [self.expr(arg) for arg in node.args]
        if isinstance(node.func, ast.Name):
            name = node.func.id
            if name in self.names:
                self.fail("Local values cannot be called.")
            if name == "range" and 1 <= len(args) <= 3 and all(type(v) is int for v in args):
                return range(*args)
            if name == "len" and len(args) == 1 and type(args[0]) in (dict, list, str, range):
                return len(args[0])
            if name == "digest" and len(args) == 2 and type(args[0]) is str and type(args[1]) is int:
                self.tick(200)
                return sha_nonce(*args)
        if isinstance(node.func, ast.Attribute):
            obj = self.expr(node.func.value)
            if node.func.attr == "get" and type(obj) is dict and 1 <= len(args) <= 2:
                key = self.scalar(args[0])
                default = self.scalar(args[1]) if len(args) == 2 else None
                return obj.get(key, default)
            if node.func.attr == "startswith" and type(obj) is str and len(args) == 1 and type(args[0]) is str:
                return obj.startswith(args[0])
        self.fail("Unsupported function or method call.")

    def expr(self, node):
        self.tick()
        if isinstance(node, ast.Name):
            if node.id not in self.names:
                self.fail("Variable has not been assigned.")
            return self.names[node.id]
        if isinstance(node, ast.Constant):
            return self.scalar(node.value)
        if isinstance(node, ast.List):
            self.reserve(len(node.elts))
            return [self.scalar(self.expr(v)) for v in node.elts]
        if isinstance(node, ast.Dict):
            self.reserve(len(node.keys))
            return {self.scalar(self.expr(k)): self.scalar(self.expr(v)) for k, v in zip(node.keys, node.values)}
        if isinstance(node, ast.Subscript):
            obj, key = self.slot(node)
            return obj[key]
        if isinstance(node, ast.BinOp):
            return self.binary(node.op, self.expr(node.left), self.expr(node.right))
        if isinstance(node, ast.UnaryOp):
            value = self.expr(node.operand)
            if isinstance(node.op, ast.Not):
                return not value
            if type(value) is int:
                return -value if isinstance(node.op, ast.USub) else value
        if isinstance(node, ast.Compare):
            a = self.expr(node.left)
            for op, operand in zip(node.ops, node.comparators):
                b = self.expr(operand)
                if not self.compare(op, a, b):
                    return False
                a = b
            return True
        if isinstance(node, ast.BoolOp):
            for operand in node.values:
                value = self.expr(operand)
                if bool(value) == isinstance(node.op, ast.Or):
                    break
            return value
        if isinstance(node, ast.Call):
            return self.call(node)
        self.fail("Unsupported expression.")

    def assign(self, target, value, op=None):
        if isinstance(target, ast.Name):
            if op:
                value = self.binary(op, self.expr(target), value)
            self.names[target.id] = value
        elif isinstance(target, ast.Subscript):
            obj, key = self.slot(target)
            if op:
                value = self.binary(op, obj[key], value)
            if type(obj) is dict and key not in obj:
                self.reserve(1)
            obj[key] = self.scalar(value)
        else:
            self.fail("Use a variable or a dictionary/list subscript as a target.")

    def block(self, body):
        for stmt in body:
            self.tick()
            if isinstance(stmt, ast.Assign):
                value = self.expr(stmt.value)
                for target in stmt.targets:
                    self.assign(target, value)
            elif isinstance(stmt, ast.AugAssign):
                self.assign(stmt.target, self.expr(stmt.value), stmt.op)
            elif isinstance(stmt, ast.If):
                self.block(stmt.body if self.expr(stmt.test) else stmt.orelse)
            elif isinstance(stmt, (ast.For, ast.While)):
                self.loop(stmt)
            elif isinstance(stmt, ast.Return):
                raise _Return(self.expr(stmt.value))
            elif isinstance(stmt, ast.Break):
                raise _Break
            elif isinstance(stmt, ast.Continue):
                raise _Continue
            elif not isinstance(stmt, ast.Pass):
                self.fail("Unsupported statement.")

    def loop(self, stmt):
        iterator = None
        if isinstance(stmt, ast.For):
            iterable = self.expr(stmt.iter)
            if type(iterable) not in (list, dict, range, str):
                self.fail("Expected an iterable.")
            iterator = iter(iterable)
        while True:
            if iterator is None:
                if not self.expr(stmt.test):
                    break
            else:
                try:
                    self.assign(stmt.target, next(iterator))
                except StopIteration:
                    break
            self.tick()
            try:
                self.block(stmt.body)
            except _Break:
                return
            except _Continue:
                continue
        self.block(stmt.orelse)


def run(source: str, args: list, limit: int):
    """Evaluate solve with private input copies; return (value, consumed work)."""
    if type(args) is not list or len(args) > 8 or type(limit) is not int or not 1 <= limit <= 2_000_000:
        raise VMError("Invalid interpreter inputs or work budget.")
    body, names = _function(source, len(args))
    vm = _Machine(limit)
    try:
        vm.names = {name: vm.input(arg) for name, arg in zip(names, args)}
        vm.block(body)
    except _Return as result:
        value = result.args[0]
        if type(value) in SCALARS + (dict, list):
            return value, vm.units
        vm.fail("Invalid solve return value.")
    except VMError:
        raise
    except (LookupError, ArithmeticError, RecursionError, TypeError, ValueError, RuntimeError, _Break, _Continue):
        raise VMError("Invalid operation in solve.", vm.units) from None
    vm.fail("solve must return a value.")
