# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
# License: LGPL-2.1-or-later, see the LICENSE file of the distribution.
"""Entry point for ``python -m deskcheck``, which the background folder survey uses."""

import sys

from deskcheck.cli import main

sys.exit(main())
