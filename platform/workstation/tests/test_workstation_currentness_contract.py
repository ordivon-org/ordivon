from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_historical_inventory_is_not_misnamed_current() -> None:
    assert not (ROOT / "inventory/current-substrate.md").exists()
    historical = ROOT / "inventory/historical-substrate-census-2026-09-14.md"
    assert historical.exists()
    text = historical.read_text(encoding="utf-8")
    assert "dated evidence only" in text
    assert "must not be used as a current service-state" in text


def test_current_service_docs_do_not_name_retired_owners() -> None:
    n8n = (ROOT / "docs/N8N_SERVICE.md").read_text(encoding="utf-8")
    assert "**Workstation v2** owns the n8n service desired state" in n8n
    assert "Operations v2" not in n8n
    assert "shared Operations PostgreSQL" not in n8n

    jev = (ROOT / "docs/JEV_FASTPATH_PROVIDER.md").read_text(encoding="utf-8")
    assert "Agent Service" not in jev
    assert "Harness/Agent Automation" in jev

    n8n_env = (ROOT / "n8n/n8n.env").read_text(encoding="utf-8")
    assert "managed by Workstation v2" in n8n_env
    assert "managed by Operations v2" not in n8n_env

    pgdata = (ROOT / "postgresql/postgresql-pgdata.conf").read_text(encoding="utf-8")
    assert "Managed by Ordivon Workstation v2" in pgdata
    assert "Managed by Ordivon Operations v2" not in pgdata



def test_cloudflare_canonical_doc_ids_form_one_consistent_family() -> None:
    readme = (ROOT / "providers/cloudflare/README.md").read_text(encoding="utf-8")
    operations = (ROOT / "providers/cloudflare/docs/operations.md").read_text(encoding="utf-8")
    reliability = (ROOT / "providers/cloudflare/docs/reliability.md").read_text(encoding="utf-8")
    security = (ROOT / "providers/cloudflare/docs/security.md").read_text(encoding="utf-8")
    release = (ROOT / "providers/cloudflare/docs/release.md").read_text(encoding="utf-8")

    assert "id: cloudflare-provider.capabilities" in readme
    assert "id: cloudflare-provider.operations" in operations
    assert "id: cloudflare-provider.reliability" in reliability
    assert "id: cloudflare-provider.security" in security
    assert "id: cloudflare-provider.release" in release

    family = "\n".join((readme, operations, reliability, security, release))
    assert "world.cloudflare." not in family
    assert "world.authority" not in family




def test_old_standalone_path_cutover_is_explicitly_historical() -> None:
    text = (ROOT / "docs/CANONICAL_PATH_CUTOVER_R6.md").read_text(encoding="utf-8")
    assert "Historical record" in text
    assert "/root/projects/ordivon/platform/workstation" in text
    assert "must not be used as the current canonical repository locator" in text



def test_legacy_persistent_state_locator_is_named_as_compatibility_not_owner() -> None:
    versions = (ROOT / "tofu/agent-birth-handoff/versions.tf").read_text(encoding="utf-8")
    readme = (ROOT / "tofu/agent-birth-handoff/README.md").read_text(encoding="utf-8").lower()
    authority = (ROOT / "docs/authority.md").read_text(encoding="utf-8").lower()

    assert "/var/lib/ordivon/operations-v2/tofu/agent-birth-handoff/terraform.tfstate" in versions
    assert "legacy persistent state locator" in readme
    assert "legacy persistent state locators" in authority


def test_wsl_requalification_doc_uses_required_services_not_second_control_plane() -> None:
    text = (ROOT / "docs/WSL_SUBSTRATE_RESILIENCE_R1.md").read_text(encoding="utf-8")
    assert "post-recovery required-service requalification" in text
    assert "control-plane requalification" not in text

def test_temporal_production_docs_do_not_present_retired_blue_as_pre_cutover() -> None:
    production = (ROOT / "docs/TEMPORAL_PRODUCTION_GREEN.md").read_text(encoding="utf-8")
    config = (ROOT / "temporal/production.yaml").read_text(encoding="utf-8")
    retirement = (ROOT / "docs/TEMPORAL_BLUE_RETIREMENT.md").read_text(encoding="utf-8")

    assert "BLUE DEV TEMPORAL RETIRED" in retirement
    assert "127.0.0.1:17233" in production
    assert "historical Agent Automation dev cluster on `127.0.0.1:7233` is retired" in production
    assert "Old dogfood/dev cluster remains on 127.0.0.1:7233 until explicit cutover." not in config
    assert "historical 127.0.0.1:7233 dev cluster is retired" in config
