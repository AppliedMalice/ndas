"""Narrowband Datagram Adaptation Sublayer (NDAS).

Reference implementation of draft-pesce-ndas-morse-00 Section 5.

The modules in this package are bearer-independent and dependency-free
(standard library only), so that the protocol can be exercised anywhere.
The bearer mappings live in the sibling packages ``ipmorse``, ``ipjs8`` and
``ipjtty``; only their modems need numpy.
"""

__version__ = "0.1.0"
