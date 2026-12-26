.PHONY: init plan apply status check

export OVERLAY
export MODE
export APPROVE_DISK_DELETES
export CONFIRM
export DESTROY

init plan apply status check:
	@python3 scripts/deploy.py $@
