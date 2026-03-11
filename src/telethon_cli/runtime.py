import asyncio
import inspect

from telethon import TelegramClient

from .config import load_client_config
from .errors import CLIError

try:
    from telethon.tl.tlobject import TLRequest
except ImportError:  # pragma: no cover - covered once bootstrap runs
    TLRequest = None


NO_AUTO_CONNECT_METHODS = frozenset({
    "connect",
    "disconnect",
    "is_connected",
    "set_proxy",
})


def _validate_call(target, args, kwargs, label):
    try:
        signature = inspect.signature(target)
    except (TypeError, ValueError):
        return

    try:
        signature.bind(*args, **kwargs)
    except TypeError as exc:
        raise CLIError("Invalid arguments for {}: {}".format(label, exc)) from exc


async def _maybe_await(value):
    if inspect.isawaitable(value):
        return await value
    return value


def _run(value):
    if inspect.isawaitable(value):
        return asyncio.run(value)
    return value


def create_client(namespace):
    config = load_client_config(namespace)
    return TelegramClient(config.session, config.api_id, config.api_hash)


async def _invoke_request_with_client(namespace, request):
    if TLRequest is not None and not isinstance(request, TLRequest):
        raise CLIError("Client invocation expects a TLRequest instance")

    client = create_client(namespace)
    async with client:
        return await client(request)


async def _run_public_command_async(namespace, command, args, kwargs):
    client = create_client(namespace)
    method = getattr(client, command.name)
    _validate_call(method, args, kwargs, command.dotted_path)

    if command.name in NO_AUTO_CONNECT_METHODS:
        return await _maybe_await(method(*args, **kwargs))

    async with client:
        return await _maybe_await(method(*args, **kwargs))


def run_public_command(namespace, command, args, kwargs):
    return _run(_run_public_command_async(namespace, command, args, kwargs))


def run_project_call(namespace, target, *, method_name=None, init_args=None,
                     init_kwargs=None, args=None, kwargs=None, client_invoke=False):
    init_args = [] if init_args is None else init_args
    init_kwargs = {} if init_kwargs is None else init_kwargs
    args = [] if args is None else args
    kwargs = {} if kwargs is None else kwargs

    if inspect.isclass(target):
        _validate_call(target, init_args, init_kwargs, "{}.__init__".format(target.__qualname__))
        instance = target(*init_args, **init_kwargs)

        if method_name:
            method = getattr(instance, method_name, None)
            if method is None:
                raise CLIError("Class '{}' has no method '{}'".format(target.__qualname__, method_name))
            if not callable(method):
                raise CLIError("'{}' on '{}' is not callable".format(method_name, target.__qualname__))
            _validate_call(method, args, kwargs, "{}.{}".format(target.__qualname__, method_name))
            return _run(method(*args, **kwargs))

        if client_invoke:
            return _run(_invoke_request_with_client(namespace, instance))

        return instance

    if client_invoke:
        if callable(target):
            _validate_call(target, args, kwargs, getattr(target, "__qualname__", repr(target)))
            request = _run(target(*args, **kwargs))
        else:
            request = target
        return _run(_invoke_request_with_client(namespace, request))

    if callable(target):
        _validate_call(target, args, kwargs, getattr(target, "__qualname__", repr(target)))
        return _run(target(*args, **kwargs))

    if args or kwargs or init_args or init_kwargs or method_name:
        raise CLIError("Target '{}' is not callable".format(target))
    return target
