.PHONY: up down reset ps logs test smoke sim-logs

up:            ## build and start everything
	docker compose up -d --build

down:          ## stop (keeps data)
	docker compose down

reset:         ## stop and delete all data volumes (fresh demo)
	docker compose down -v

ps:
	docker compose ps

logs:          ## follow central + collector logs
	docker compose logs -f central-api collector-hk collector-sg

sim-logs:      ## follow simulated device output
	docker compose logs -f sim-cisco-sw sim-fortigate sim-idrac sim-ilo sim-apc-ups sim-cisco-rtr sim-xcc mock-web

test:          ## unit tests (run inside containers)
	docker build -q --build-arg DEV=1 -t netwatch-central-test central >/dev/null
	docker run --rm netwatch-central-test python -m pytest -q
	docker build -q --build-arg DEV=1 -t netwatch-collector-test collector >/dev/null
	docker run --rm netwatch-collector-test python -m pytest -q -p no:cacheprovider
	cd web && npm ci --no-audit --no-fund >/dev/null && npx tsc --noEmit

smoke:         ## end-to-end checks against the running stack
	./scripts/smoke.sh
