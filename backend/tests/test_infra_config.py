"""Infrastructure files stay in step with the code."""
from app.config import REPO_ROOT


def test_local_stack_mounts_every_migration_in_order():
    compose = (REPO_ROOT / "infra/compose.local.yaml").read_text()
    files = sorted(p.name for p in (REPO_ROOT / "supabase/migrations").glob("*.sql"))
    for i, name in enumerate(files, start=1):
        assert f"../supabase/migrations/{name}:/docker-entrypoint-initdb.d/{i:02d}.sql:ro" in compose, name


def test_nginx_snippets_are_mounted_wherever_they_are_included():
    prod = (REPO_ROOT / "infra/nginx/prod.conf").read_text()
    compose = (REPO_ROOT / "infra/compose.yaml").read_text()
    for snippet in ("common.conf", "sse.conf", "cloudflare-realip.conf", "telegram-allow.conf"):
        if f"snippets/{snippet}" in prod:
            assert f"./nginx/{snippet}:/etc/nginx/snippets/{snippet}:ro" in compose, snippet


def test_every_image_is_pinned():
    import re
    compose = (REPO_ROOT / "infra/compose.yaml").read_text()
    third_party = re.findall(r"image:\s*([^\s]+)", compose)
    for img in third_party:
        if img.startswith("prcuisa/"):
            continue
        assert "@sha256:" in img and not img.split("@")[0].endswith(":latest"), img
