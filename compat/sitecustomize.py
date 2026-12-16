"""Applied to the collector and its Windows multiprocessing descendants."""
import os
try:
    from network_guard import install
    install()
    from protocol_credentials import install as install_credentials
    install_credentials()
except BaseException:
    os.write(2, b"collector_guard_bootstrap_failed\n")
    os._exit(78)
