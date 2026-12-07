import shutil
import sys
import types

import pytest

requires_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")

# pycoral.utils.edgetpu loads libedgetpu.so.1, which exists only in the container / on the Pi.
# The tests never talk to a real Edge TPU, so a stub is enough elsewhere.
try:
    import pycoral.utils.edgetpu  # noqa: F401
except ImportError:
    stub = types.ModuleType("pycoral.utils.edgetpu")
    stub.list_edge_tpus = list
    stub.make_interpreter = lambda *args, **kwargs: None
    sys.modules["pycoral.utils.edgetpu"] = stub
