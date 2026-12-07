"""Compile a tiny, reviewed subset of Python for the synthetic Nova handler."""
import ast

MAX_HANDLER = 4096
PARAMETERS = ("db", "activation_id", "customer_id", "retry_flag")


def _key(node):
    return ast.dump(node, include_attributes=False)


_ACCEPT = _key(ast.parse('return 200, {"status": "accepted", "activation_id": activation_id}').body[0])


def _is_failure(node):
    if not isinstance(node, ast.Tuple) or len(node.elts) != 2:
        return False
    status, body = node.elts
    if not isinstance(status, ast.Constant) or type(status.value) is not int or status.value != 500:
        return False
    if (not isinstance(body, ast.Dict) or len(body.keys) != 1
            or not isinstance(body.keys[0], ast.Constant) or body.keys[0].value != "error"):
        return False
    message = body.values[0]
    return (isinstance(message, ast.Constant) and type(message.value) is str
            and 0 < len(message.value) <= 120 and message.value.isprintable())


_TESTS = {_key(ast.parse(test, mode="eval").body) for test in ("retry_flag", "not retry_flag")}
_SIGNATURE = ast.parse(f"def f({', '.join(PARAMETERS)}): pass").body[0]
assert isinstance(_SIGNATURE, ast.FunctionDef)
_PARAMETERS = _key(_SIGNATURE.args)


def compile_handler(source: str, original: bytes) -> bytes:
    """Return canonical source; never execute or reuse the submitted Python text."""
    try:
        sized = type(source) is str and 0 < len(source.encode("utf-8")) <= MAX_HANDLER
        if not sized:
            raise ValueError("Provide one handler of at most 4096 UTF-8 bytes.")
        original_function = ast.parse(original).body[-1]
        if not isinstance(original_function, ast.FunctionDef):
            raise ValueError("Invalid baseline function")
        insert, = (_key(line) for line in original_function.body if isinstance(line, ast.Expr))
        module = ast.parse(source)
        function, = module.body[1:] if ast.get_docstring(module) is not None else module.body
    except (SyntaxError, UnicodeError, RecursionError, ValueError) as exc:
        raise ValueError("Provide one supported perform_activation function (at most 4096 UTF-8 bytes).") from exc
    if (not isinstance(function, ast.FunctionDef) or function.name != "perform_activation"
            or _key(function.args) != _PARAMETERS or function.decorator_list or function.returns is not None
            or function.type_params):
        raise ValueError("Keep the original perform_activation signature and provide no decorators or annotations.")
    if sum(1 for _ in ast.walk(function)) > 160:
        raise ValueError("The handler exceeds the lab's size limit.")

    def block(lines, depth=0):
        always_returns = False
        for line in lines:
            if always_returns:
                raise ValueError("Remove unreachable statements from the handler.")
            if _key(line) == insert:
                continue
            if isinstance(line, ast.Return) and (_key(line) == _ACCEPT or _is_failure(line.value)):
                always_returns = True
            elif isinstance(line, ast.If) and depth == 0 and _key(line.test) in _TESTS:
                yes, no = block(line.body, depth + 1), block(line.orelse, depth + 1)
                always_returns = yes and no
            else:
                raise ValueError("Only retry_flag branches, the original parameterized insert, and supported return values are allowed.")
        return always_returns

    if not block(function.body):
        raise ValueError("Every activation path must return a supported result.")
    return (ast.unparse(function) + "\n").encode("utf-8")
