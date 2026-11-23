"""What the generated sellers sell: kinds of suppliers of a training company and their items.

Plain data, kept apart from the record model. Columns of `Item`: name, unit, VAT rate
code (FA(3) P_12 spelling), unit net price min / max / step (PLN, as strings), quantity
min / max, and whether quantities move in half units (hours). Rates follow common Polish
practice: catering and accommodation 8%, printed books with ISBN 5%, insurance and
vocational training exempt (`zw`, with the legal basis of the seller kind), the rest 23%.
Laptops are annex-15 goods (`annex_15`): the generator keeps invoices with them at or
below 15 000 PLN gross, so none requires split payment (MPP). Monitors, docking stations,
mice and software are not in annex 15.
"""

from dataclasses import dataclass
from typing import Final


@dataclass(frozen=True, slots=True)
class Item:
    name: str
    unit: str
    rate: str
    price_min: str
    price_max: str
    price_step: str = "0.01"
    quantity_min: int = 1
    quantity_max: int = 1
    half_quantities: bool = False
    # Goods listed in annex 15 of the VAT act (split payment above 15 000 PLN gross).
    annex_15: bool = False


@dataclass(frozen=True, slots=True)
class SellerKind:
    weight: int
    name_prefixes: tuple[str, ...]
    items: tuple[Item, ...]
    # Legal basis printed for exempt (`zw`) lines of this seller (FA(3) P_19A).
    exemption_basis: str | None = None
    # Restricts the legal forms (e.g. insurers are joint-stock companies); None = any.
    legal_forms: tuple[str, ...] | None = None


_R23, _R8, _R5, _ZW = "23", "8", "5", "zw"

# fmt: off
SELLER_KINDS: Final[tuple[SellerKind, ...]] = (
    SellerKind(14, ("Centrum Konferencyjne", "Hotel", "Dom Konferencyjny"), (
        Item("Wynajem sali szkoleniowej", "godz.", _R23, "80", "250", "5", 4, 40),
        Item("Wynajem sali konferencyjnej – pełny dzień", "dzień", _R23, "900", "2600", "50", 1, 3),
        Item("Przerwa kawowa dla uczestników szkolenia", "os.", _R8, "18", "45", "0.50", 8, 40),
        Item("Obiad dwudaniowy dla uczestników", "os.", _R8, "35", "75", "1", 8, 40),
        Item("Nocleg w pokoju jednoosobowym ze śniadaniem", "doba", _R8, "220", "480", "10", 1, 12),
        Item("Wynajem rzutnika multimedialnego z ekranem", "dzień", _R23, "80", "250", "10", 1, 3),
    )),
    SellerKind(10, ("Catering", "Bistro", "Smaki"), (
        Item("Usługa cateringowa – szkolenie stacjonarne", "usł.", _R8, "450", "3200", "10"),
        Item("Lunch box dla kursantów", "szt.", _R8, "24", "42", "0.50", 10, 60),
        Item("Serwis kawowy (kawa, herbata, ciastka)", "os.", _R8, "15", "32", "0.50", 10, 60),
        Item("Dowóz i obsługa kelnerska", "usł.", _R8, "150", "600", "10"),
    )),
    SellerKind(12, ("Drukarnia", "Poligrafia", "Studio Druku"), (
        Item("Druk materiałów szkoleniowych A4, kolor", "szt.", _R23, "0.35", "1.60", "0.05", 100, 2000),
        Item("Oprawa skryptów (bindowanie)", "szt.", _R23, "2.50", "7.00", "0.10", 20, 300),
        Item("Druk certyfikatów na papierze ozdobnym", "szt.", _R23, "1.20", "4.50", "0.10", 50, 500),
        Item("Roll-up reklamowy 85×200 cm z torbą", "szt.", _R23, "160", "320", "5", 1, 4),
        Item("Podręcznik kursanta z numerem ISBN (książka drukowana)", "szt.", _R5, "18", "65", "0.50", 20, 300),
    )),
    SellerKind(10, ("Komputery", "IT Serwis", "Sklep Komputerowy"), (
        Item('Laptop 15,6" i5, 16 GB RAM, SSD 512 GB', "szt.", _R23, "2800", "4600", "10", 1, 10, annex_15=True),
        Item('Monitor 27" IPS', "szt.", _R23, "650", "1400", "10", 1, 10),
        Item("Stacja dokująca USB-C", "szt.", _R23, "290", "780", "10", 1, 10),
        Item("Licencja oprogramowania biurowego – 12 mies.", "szt.", _R23, "350", "900", "1", 1, 25),
        Item("Licencja antywirusowa – 1 stanowisko, 12 mies.", "szt.", _R23, "60", "190", "1", 1, 25),
        Item("Mysz bezprzewodowa", "szt.", _R23, "39", "149", "1", 1, 20),
    )),
    SellerKind(10, ("Usługi Informatyczne", "Software", "Systemy IT"), (
        Item("Administracja serwerem i siecią", "godz.", _R23, "120", "260", "10", 2, 40, True),
        Item("Abonament platformy e-learningowej – 50 użytkowników", "mies.", _R23, "450", "1800", "50", 1, 3),
        Item("Wdrożenie modułu rejestracji kursantów", "usł.", _R23, "2500", "14000", "100"),
        Item("Hosting i kopie zapasowe – 12 mies.", "usł.", _R23, "600", "2400", "50"),
        Item("Wsparcie techniczne użytkowników", "godz.", _R23, "90", "180", "10", 1, 20, True),
    )),
    SellerKind(8, ("Kurier", "Ekspres", "Przesyłki"), (
        Item("Przesyłka kurierska krajowa do 5 kg", "szt.", _R23, "14.90", "29.90", "1", 1, 40),
        Item("Przesyłka kurierska krajowa do 30 kg", "szt.", _R23, "29.90", "69.90", "1", 1, 15),
        Item("Przesyłka paletowa", "szt.", _R23, "180", "390", "10", 1, 3),
        Item("Opłata za pobranie", "szt.", _R23, "4.90", "9.90", "1", 1, 10),
    )),
    SellerKind(8, ("Serwis Sprzątający", "Czystość", "Clean Service"), (
        Item("Sprzątanie sal szkoleniowych i biura – miesięcznie", "mies.", _R23, "1800", "5200", "50"),
        Item("Mycie okien", "m²", _R23, "6", "14", "0.50", 40, 300),
        Item("Pranie wykładzin", "m²", _R23, "8", "18", "0.50", 30, 250),
        Item("Środki czystości i higieniczne", "kpl.", _R23, "120", "480", "10", 1, 4),
    )),
    SellerKind(8, ("Biuro", "Papiernik", "Artykuły Biurowe"), (
        Item("Papier ksero A4 80 g/m²", "ryza", _R23, "17.90", "27.90", "1", 5, 100),
        Item("Segregator A4 75 mm", "szt.", _R23, "6.90", "14.90", "1", 10, 100),
        Item("Blok do flipchartu", "szt.", _R23, "18", "39", "1", 2, 30),
        Item("Markery suchościeralne – zestaw 4 kolory", "kpl.", _R23, "14", "35", "1", 2, 30),
        Item("Długopisy z nadrukiem logo", "szt.", _R23, "1.20", "3.90", "0.10", 100, 1000),
    )),
    SellerKind(6, ("Wydawnictwo", "Księgarnia"), (
        Item("Podręcznik „Bezpieczeństwo i higiena pracy w praktyce”", "szt.", _R5, "39", "89", "1", 5, 60),
        Item("Zbiór zadań egzaminacyjnych – kwalifikacje zawodowe", "szt.", _R5, "29", "69", "1", 5, 60),
        Item("Poradnik „Obsługa wózków jezdniowych”", "szt.", _R5, "25", "59", "1", 5, 60),
    )),
    SellerKind(7, ("Akademia", "Instytut Szkoleń", "Ośrodek Kształcenia"), (
        Item("Usługa kształcenia zawodowego – kurs dla kadry instruktorskiej", "os.", _ZW, "450", "1900", "50", 1, 8),
        Item("Egzamin wewnętrzny z wydaniem zaświadczenia", "os.", _ZW, "120", "450", "10", 1, 8),
        Item("Wynajem symulatora szkoleniowego", "dzień", _R23, "600", "2200", "50", 1, 5),
        Item("Opracowanie materiałów dydaktycznych", "usł.", _R23, "800", "4500", "100"),
    ), exemption_basis="art. 43 ust. 1 pkt 29 lit. a ustawy o VAT"),
    SellerKind(4, ("Towarzystwo Ubezpieczeń", "Ubezpieczenia"), (
        Item("Ubezpieczenie sprzętu elektronicznego – polisa roczna", "usł.", _ZW, "380", "2400", "10"),
        Item("Ubezpieczenie NNW uczestników kursu", "os.", _ZW, "12", "45", "1", 10, 80),
        Item("Ubezpieczenie OC działalności – rata kwartalna", "usł.", _ZW, "450", "1600", "10"),
    ), exemption_basis="art. 43 ust. 1 pkt 37 ustawy o VAT", legal_forms=("S.A.",)),
)
# fmt: on

# (legal form, weight); None = sole trader, named "<prefix> <first name> <last name>".
LEGAL_FORMS: Final[tuple[tuple[str | None, int], ...]] = (
    ("sp. z o.o.", 45),
    ("S.A.", 8),
    ("sp.j.", 10),
    ("sp.k.", 7),
    ("s.c.", 8),
    (None, 22),
)

# Invoice-number styles; each invoice uses one. `seq` is the seller's running number.
NUMBER_STYLES: Final[tuple[str, ...]] = (
    "FV/{seq}/{mm}/{yyyy}",
    "{yyyy}/{mm}/{seq:04d}",
    "F-{seq:05d}/{yyyy}",
    "FV {seq}/{yyyy}",
    "{seq:03d}/{mm}/{yy}",
    "FS/{yyyy}/{seq:06d}",
)
