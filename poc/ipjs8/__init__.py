"""JS8 bearer mapping.  draft-pesce-ndas-js8-00.

``burst``, ``frame``, ``slots`` and ``base32`` are dependency-free.  ``api`` speaks the JS8Call
JSON interface over TCP; ``fakejs8call`` is a simulator that speaks the same
interface so the mapping can be tested without JS8Call, a radio or a licence.
``nativesim`` does the same for J-NATIVE above the LDPC code.
"""
__version__ = "0.1.0"
