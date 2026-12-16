# Build the Internet-Drafts.
#
# Source of truth is the xml2rfc v3 XML, which is also the submission format
# the IETF Datatracker wants.  Nothing is generated from Markdown.
XML2RFC ?= ../.venv/bin/xml2rfc
DRAFTS  := draft-pesce-ndas-morse-00 \
           draft-pesce-ndas-js8-00 \
           draft-pesce-ndas-jtty-00

.PHONY: all txt html check clean submit-check

all: txt html

txt: $(DRAFTS:=.txt)
html: $(DRAFTS:=.html)

%.txt: %.xml
	$(XML2RFC) --text --no-network $<

%.html: %.xml
	$(XML2RFC) --html --no-network $<

# What to look at before submitting.  idnits is the real checker.  It is a
# shell/gawk script, not a pip package: fetch it from
# https://github.com/ietf-tools/idnits (needs gawk), or upload the draft to
# https://author-tools.ietf.org/idnits, or rely on the Datatracker's checks.
# Text is normalized to one line before matching, because the required
# boilerplate is line-wrapped in the output.
check: txt
	@fail=0; \
	for d in $(DRAFTS); do \
	  printf '%-32s ' $$d; \
	  flat=$$(tr '\n' ' ' < $$d.txt | tr -s ' '); \
	  over=$$(awk 'length>72{n++}END{print n+0}' $$d.txt); \
	  if [ "$$over" != "0" ]; then echo "FAIL: $$over lines over 72 columns"; fail=1; continue; fi; \
	  echo "$$flat" | grep -q 'submitted in full conformance with the provisions of BCP 78 and BCP 79' || \
	    { echo 'FAIL: missing the BCP 78/79 submission statement'; fail=1; continue; }; \
	  echo "$$flat" | grep -q "Copyright (c) $$(date +%Y) IETF Trust" || \
	    { echo 'FAIL: missing the copyright notice'; fail=1; continue; }; \
	  echo "$$flat" | grep -q 'This Internet-Draft will expire on' || \
	    { echo 'FAIL: missing the expiry statement'; fail=1; continue; }; \
	  for want in 'Security Considerations' 'IANA Considerations' \
	              'Normative References' 'Informative References'; do \
	    echo "$$flat" | grep -q "$$want" || \
	      { echo "FAIL: no $$want"; fail=1; continue 2; }; \
	  done; \
	  echo "$$flat" | grep -qE "Author.{1,2} Address" || \
	    { echo "FAIL: no Authors' Addresses"; fail=1; continue; }; \
	  if echo "$$flat" | grep -qE 'TODO|FIXME|\[\[|\?\?\?'; then \
	    echo 'FAIL: placeholder text remains'; fail=1; continue; \
	  fi; \
	  if echo "$$flat" | grep -qE '\bWB1FTL\b'; then \
	    echo 'FAIL: a real call sign appears; examples must use QA1ABC/QB2DEF'; \
	    fail=1; continue; \
	  fi; \
	  echo "ok  $$(wc -l < $$d.txt) lines, $$(echo "$$flat" | wc -w | tr -d ' ') words"; \
	done; \
	[ $$fail -eq 0 ] || exit 1
	@echo
	@echo "A sanity check, not idnits.  Before submitting, run idnits and let"
	@echo "the Datatracker submission tool check the XML.  Note that JS8-NDAS-MASK"
	@echo "in the JS8 draft is a deliberate placeholder for a value the JS8Call"
	@echo "project has yet to assign."

clean:
	rm -f $(DRAFTS:=.txt) $(DRAFTS:=.html)
