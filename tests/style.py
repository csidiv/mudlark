from rich.console import Console
from rich.text import Text

console = Console(stderr=True, highlight=False)

code = "gb--babylon//orford-ness"
timestamp = "2026-12-17T19:08:00+0000"
source = "environment-agency"
digest = "7a03b8d1e49c21f0"
byte_size = 24816
manifest = "archive/babylon/manifest.jsonl"

width = console.width
half = width // 2

# 01 // full width
# 02 // half width
# 03 // half width + box drawing

for label, span, prefix, suffix in (
    ("01 // full width", width, "", ""),
    ("02 // half width", half, "", " //"),
    ("03 // half width + box drawing", half, "┌─", " //"),
):
    console.print(f"\n[dim]{label}[/dim]\n")

    console.print("→ request    GET")
    console.print("← response   200 / HTTP/1.1")
    console.print(f"↓ touchdown. {byte_size:,} bytes")

    for title, status in (
        ("ACQUISITION", "⊢ filed."),
        ("IN CUSTODY", "⊬ held."),
    ):
        console.print()

        console.print(
            Text.assemble(
                prefix,
                (
                    f" {title}{suffix}".ljust(span - len(prefix)),
                    "reverse",
                ),
            )
        )

        console.print(
            "│\n"
            f"│  {code}\n"
            f"│  {timestamp}\n"
            "│\n"
            f"│  source    {source}\n"
            f"│  sha256    {digest}…\n"
            f"│  bytes     {byte_size:,}\n"
            "│",
            markup=False,
        )

        console.print(f"└─ [bold]{status}[/bold]")

    console.print()

    console.print(
        Text.assemble(
            prefix,
            (
                f" LEDGER{suffix}".ljust(span - len(prefix)),
                "reverse",
            ),
        )
    )

    console.print(f"│  recorded  {digest}….json")

    console.print(
        Text.assemble(
            "└─ +1",
            (f" / {manifest}.", "dim"),
        )
    )

console.print()
