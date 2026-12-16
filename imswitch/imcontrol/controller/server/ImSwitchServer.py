import asyncio
import inspect
import threading
import Pyro5
import Pyro5.server
from imswitch.imcommon.framework import Worker
from imswitch.imcommon.model import initLogger
from ._serialize import register_serializers
from fastapi import FastAPI, HTTPException
from fastapi.openapi.utils import get_openapi
import uvicorn
from functools import wraps

app = FastAPI()


def serializeApiResult(value):
    """ Turn API return values that are live objects into transport-safe
    data: anything exposing ``to_dict()`` (e.g. a ScanRunHandle) becomes its
    dict; everything else is returned as is. """
    if isinstance(value, (dict, list, tuple, str, bytes, int, float, bool)) or value is None:
        return value
    toDict = getattr(value, 'to_dict', None)
    if callable(toDict):
        return toDict()
    return value


def _jsonSafe(value):
    """ ``value`` as JSON can carry it: arrays become lists, non-finite
    floats ``None`` (JSON has no NaN), and what has no JSON form is refused
    with a message instead of an unexplained 500. """
    import math
    import numpy as np
    if isinstance(value, np.ndarray):
        return _jsonSafe(value.tolist())
    if isinstance(value, np.generic):
        return _jsonSafe(value.item())
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, (list, tuple, set)):
        return [_jsonSafe(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _jsonSafe(v) for k, v in value.items()}
    if isinstance(value, bytes):
        return value.decode('utf-8', 'replace')
    if value is None or isinstance(value, (str, int, bool)):
        return value
    toDict = getattr(value, 'to_dict', None)
    if callable(toDict):
        return _jsonSafe(toDict())
    raise HTTPException(
        status_code=501,
        detail=f"This call returns a {type(value).__name__}, which cannot be "
               f"sent over REST; call it from a script or over Pyro.")


def _errorText(error):
    """ The message of an exception for a client: ``KeyError`` quotes its
    key, so use the key itself. """
    if isinstance(error, KeyError) and len(error.args) == 1:
        return f"Unknown name: {error.args[0]}"
    return str(error) or type(error).__name__


class ImSwitchServer(Worker):

    def __init__(self, api, setupInfo):
        super().__init__()

        self.__logger = initLogger(self, tryInheritParent=True)
        self._api = api
        self._name = setupInfo.pyroServerInfo.name
        self._host = setupInfo.pyroServerInfo.host
        self._port = setupInfo.pyroServerInfo.port

        self._paused = False
        self._canceled = False
        self._uvicorn_server = None
        self._pyro_daemon = None
        self._pyro_thread = None
        self._uvicorn_loop = None

    def run(self):
        try:
            self.createAPI()
        except Exception:
            # Without this the thread died here and neither server started.
            self.__logger.exception("Couldn't build the REST API; the REST "
                                    "server will miss some or all calls.")
        
        if str(self._host) not in ('127.0.0.1', 'localhost', '::1'):
            self.__logger.warning(
                f'The remote server listens on {self._host}, not only on this '
                f'computer: anyone who can reach it on the network can switch '
                f'lasers and move stages. It has no authentication.')

        # Start FastAPI/uvicorn server in non-blocking mode on configured host/port
        # Use port+1000 for uvicorn to avoid conflict with Pyro daemon
        uvicorn_port = self._port + 1000
        config = uvicorn.Config(
            app,
            host=self._host,
            port=uvicorn_port,
            log_level="info"
        )
        self._uvicorn_server = uvicorn.Server(config)
        
        # Run uvicorn in a separate thread with its own event loop
        def run_uvicorn():
            self._uvicorn_loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self._uvicorn_loop)
            try:
                serveResult = self._uvicorn_server.serve()
                if inspect.isawaitable(serveResult):
                    self._uvicorn_loop.run_until_complete(serveResult)
            finally:
                self._uvicorn_loop.close()
        
        uvicorn_thread = threading.Thread(target=run_uvicorn, daemon=True)
        uvicorn_thread.start()
        
        self.__logger.debug(f"Started FastAPI server at {self._host}:{uvicorn_port}")
        self.__logger.debug("Started server with URI -> PYRO:" + self._name + "@" + self._host + ":" + str(self._port))
        
        # Start Pyro server on configured port
        try:
            Pyro5.config.SERIALIZER = "msgpack"
            register_serializers()

            self._pyro_daemon = Pyro5.server.Daemon(host=self._host, port=self._port)
            self._pyro_daemon.register(self, self._name)
            self.__logger.debug(f"Pyro daemon registered at {self._host}:{self._port}")
            self._pyro_daemon.requestLoop()

        except Exception:
            self.__logger.exception("Couldn't start server.")
        self.__logger.debug("Loop Finished")

    def stop(self):
        """Stop both uvicorn and Pyro servers. Idempotent."""
        if self._uvicorn_server is not None:
            uvicorn_server = self._uvicorn_server
            try:
                uvicorn_server.should_exit = True
                if self._uvicorn_loop is not None and not self._uvicorn_loop.is_closed():
                    self._uvicorn_loop.call_soon_threadsafe(
                        lambda server=uvicorn_server: setattr(server, 'should_exit', True)
                    )
            except Exception as e:
                self.__logger.warning(f"Error stopping uvicorn server: {e}")
            finally:
                self._uvicorn_server = None
        
        if self._pyro_daemon is not None:
            try:
                self._pyro_daemon.shutdown()
            except Exception as e:
                self.__logger.warning(f"Error stopping Pyro daemon: {e}")
            finally:
                self._pyro_daemon = None

    def createAPI(self):
        api_dict = self._api._asdict()
        functions = api_dict.keys()

        def includeAPI(str, func):
            # response_model=None: FastAPI otherwise builds a response model
            # from the export's return annotation and refuses the ones it
            # cannot describe (np.ndarray, signal objects), which stopped
            # the whole server from starting.
            @wraps(func)
            def wrapper(*args, **kwargs):
                # A plain function, which FastAPI runs in its thread pool: as
                # a coroutine it ran on the server's one event loop, so a
                # long call (a recording, a move) kept every other client
                # waiting -- including the one asking to switch a laser off.
                try:
                    return _jsonSafe(serializeApiResult(func(*args, **kwargs)))
                except HTTPException:
                    raise
                except (ValueError, TypeError, LookupError) as e:
                    # What the caller got wrong (unknown name, bad value): a
                    # 400 that says what, not an opaque 500.
                    raise HTTPException(status_code=400, detail=_errorText(e))
                except Exception as e:
                    # Not the caller's doing. Logged (uvicorn's own log of it
                    # never reached the ImSwitch log); the client gets the
                    # message, never a stack trace.
                    self.__logger.exception(f"REST call {str} failed")
                    raise HTTPException(status_code=500, detail=_errorText(e))
            # A route whose parameters OpenAPI cannot describe (a callable)
            # would make /openapi.json and /docs fail for every route.
            before = len(app.routes)
            try:
                app.get(str, response_model=None)(wrapper)
                get_openapi(title="check", version="0", routes=[app.routes[-1]])
            except Exception:
                del app.routes[before:]
                app.get(str, response_model=None, include_in_schema=False)(wrapper)
            return wrapper

        def includePyro(func):
            @Pyro5.server.expose
            def wrapper(_server, *args, **kwargs):
                return serializeApiResult(func(*args, **kwargs))
            return wrapper

        for f in functions:
            func = api_dict[f]
            if hasattr(func, 'module'):
                module = func.module
            else:
                module = func.__module__.split('.')[-1]
            includeAPI("/"+module+"/"+f, func)
            # Pyro calls the function directly, not through the FastAPI
            # wrapper. Pyro only exposes members of the class, under
            # the API function's own name.
            setattr(type(self), f, includePyro(func))


# Copyright (C) 2020-2022 ImSwitch developers
# This file is part of ImSwitch.
#
# ImSwitch is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# ImSwitch is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
