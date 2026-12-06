# pytest's importlib mode names test modules after their folders ("gateway.tests.x")
# and would register the folder ai/gateway as the "gateway" module, hiding the real
# package. Importing the real packages first keeps them in sys.modules.
import agents  # noqa: F401
import gateway  # noqa: F401
