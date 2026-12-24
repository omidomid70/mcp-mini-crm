"""Fill the sheet with fictional demo contacts: python seed.py [--force]"""

import sys
from pathlib import Path

from dotenv import load_dotenv

from crm.sheets import COLUMNS, ContactSheet

# All people and companies are invented; example.com is reserved for examples.
SEED_CONTACTS = [
    dict(zip(COLUMNS, row))
    for row in [
        ("Ada Fictum", "ada.fictum@example.com", "Imaginary Widgets", "Asked for a product demo"),
        ("Ben Placeholder", "ben.placeholder@example.com", "Imaginary Widgets", "Technical lead"),
        ("Cleo Sample", "cleo.sample@example.com", "Nowhere Logistics", "Met at a trade fair"),
        ("Dario Mockford", "dario.mockford@example.com", "Nowhere Logistics", "Prefers email"),
        ("Elif Testmann", "elif.testmann@example.com", "Pretend Bakery", "Renewal due in spring"),
        ("Finn Dummy", "finn.dummy@example.com", "Pretend Bakery", ""),
        ("Greta Madeup", "greta.madeup@example.com", "Atlantis Energy", "Interested in reporting"),
        ("Hugo Invented", "hugo.invented@example.com", "Atlantis Energy", "Send pricing sheet"),
        ("Ines Fable", "ines.fable@example.com", "Unicorn Analytics", "Decision maker"),
        ("Jonas Notreal", "jonas.notreal@example.com", "Unicorn Analytics", ""),
        ("Kira Phantom", "kira.phantom@example.com", "Cloud Castle Studios", "Follow up in June"),
        ("Liam Illusion", "liam.illusion@example.com", "Cloud Castle Studios", "Trial user"),
        ("Mira Storybook", "mira.storybook@example.com", "Moonbase Consulting", "Referred by Ada"),
        ("Nico Figment", "nico.figment@example.com", "Moonbase Consulting", "Asked about API"),
        ("Olga Mirage", "olga.mirage@example.com", "Paper Dragon Press", "Newsletter contact"),
    ]
]


def main() -> None:
    load_dotenv(Path(__file__).with_name(".env"))
    sheet = ContactSheet.from_env()
    if sheet.rows() and "--force" not in sys.argv[1:]:
        sys.exit("The sheet already has contacts. Run with --force to replace them.")
    sheet.replace_all(SEED_CONTACTS)
    print(f"Seeded {len(SEED_CONTACTS)} contacts.")


if __name__ == "__main__":
    main()
