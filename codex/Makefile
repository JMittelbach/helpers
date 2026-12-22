.PHONY: help run test install-alias

help:
	@echo "make run            show the tokens report"
	@echo "make test           run the offline tests"
	@echo "make install-alias  add 'alias tokens=...' to ~/.zshrc or ~/.bashrc"

run:
	./codex_usage.py

test:
	python3 -B -m unittest discover -p 'test_*.py'

install-alias:
	./install_alias.sh
