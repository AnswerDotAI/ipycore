'Lazy redirect from IPython.extensions.autoreload to ipycore.autoreload.'
import importlib, sys

sys.modules[__name__] = importlib.import_module('ipycore.autoreload')
