# NDAS proof of concept
PY ?= ../.venv/bin/python

.PHONY: help test loopback tables snr clean lint

help:
	@echo "make test      - run the test suite (23 tests, no hardware)"
	@echo "make loopback  - two stations end to end through real DSP"
	@echo "make tables    - regenerate the Morse tables used by the drafts"
	@echo "make snr       - measure JTTY and Morse sensitivity (slow)"
	@echo "make lint      - byte-compile everything"

test:
	$(PY) tests/run_tests.py

loopback:
	$(PY) tools/loopback.py -v

tables:
	$(PY) tools/alphabet_report.py
	@echo
	$(PY) tools/capacity.py

snr:
	$(PY) tools/jtty_snr.py
	@echo
	$(PY) tools/morse_snr.py

lint:
	$(PY) -m compileall -q ndas ipmorse ipjtty ipjs8 tools tests ndasd.py

clean:
	find . -name __pycache__ -type d -exec rm -rf {} + 2>/dev/null || true
	rm -f *.wav tx-*.wav
