"""The client: screen, microphone, input, safety gate and HUD."""

import sys

# Multithreaded COM for every thread that imports comtypes. It must be set before
# the first import, and comtypes must never be imported on the Qt thread.
sys.coinit_flags = 0
