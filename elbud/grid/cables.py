"""Fysiska kablar, luftledningar och överföringssnitt mellan elområden."""

from dataclasses import dataclass, field
from typing import List


@dataclass
class PhysicalCable:
    """Representerar en enskild fysisk förbindelse (t.ex. NordBalt eller SydVästlänken).

    Om en kabel tas ur drift (is_operational=False) eller får nedsatt kapacitet
    (availability < 1.0) minskar automatiskt överföringskapaciteten mellan elområdena.
    """

    id: str
    name: str
    from_zone: str
    to_zone: str
    max_export_mw: float  # Max flöde från from_zone -> to_zone
    max_import_mw: float  # Max flöde från to_zone -> from_zone
    cable_type: str = "HVDC"  # "AC" (luftledning/snitt) eller "HVDC" (likströmskabel)
    is_operational: bool = True
    availability: float = 1.0  # 0.0 till 1.0 (t.ex. 0.5 vid halvfart/underhåll)
    note: str = ""

    @property
    def available_export_mw(self) -> float:
        if not self.is_operational:
            return 0.0
        return self.max_export_mw * max(0.0, min(1.0, self.availability))

    @property
    def available_import_mw(self) -> float:
        if not self.is_operational:
            return 0.0
        return self.max_import_mw * max(0.0, min(1.0, self.availability))


@dataclass
class PowerGrid:
    """Håller koll på elområden och samtliga enskilda kablar/förbindelser."""

    zones: List[str] = field(default_factory=lambda: ["SE1", "SE2", "SE3", "SE4"])
    cables: List[PhysicalCable] = field(default_factory=list)

    def get_cable(self, cable_id: str) -> PhysicalCable:
        for cable in self.cables:
            if cable.id == cable_id:
                return cable
        raise KeyError(f"Kabel '{cable_id}' hittades inte i nätet.")

    def set_cable_status(
        self, cable_id: str, is_operational: bool = True, availability: float = 1.0
    ) -> None:
        """Stäng av en kabel (t.ex. vid kabelbrott) eller begränsa dess kapacitet."""
        cable = self.get_cable(cable_id)
        cable.is_operational = is_operational
        cable.availability = availability

    def total_capacity_between(self, from_zone: str, to_zone: str) -> float:
        """Summerar tillgänglig överföringskapacitet (MW) för alla aktiva kablar mellan två områden."""
        total_mw = 0.0
        for c in self.cables:
            if c.from_zone == from_zone and c.to_zone == to_zone:
                total_mw += c.available_export_mw
            elif c.from_zone == to_zone and c.to_zone == from_zone:
                total_mw += c.available_import_mw
        return total_mw


def create_swedish_grid() -> PowerGrid:
    """Skapar det svenska stamnätet (SE1-SE4) samt de verkliga utlandskablarna."""
    cables = [
        # --- INOM SVERIGE (Snitt 1, 2 och 3 uppdelat på ledningsgrupper) ---
        PhysicalCable(
            id="snitt1_main",
            name="Snitt 1 (400 kV AC Norr-Syd)",
            from_zone="SE1",
            to_zone="SE2",
            max_export_mw=3300.0,
            max_import_mw=3300.0,
            cable_type="AC",
            note="Stamlinjer mellan Luleälven/SE1 och SE2",
        ),
        PhysicalCable(
            id="snitt2_west",
            name="Snitt 2 Väst/Central (400 kV AC)",
            from_zone="SE2",
            to_zone="SE3",
            max_export_mw=4500.0,
            max_import_mw=4500.0,
            cable_type="AC",
            note="Västra/centrala 400 kV-ledningarna SE2 -> SE3",
        ),
        PhysicalCable(
            id="snitt2_east",
            name="Snitt 2 Öst/Kust (400 kV AC)",
            from_zone="SE2",
            to_zone="SE3",
            max_export_mw=2800.0,
            max_import_mw=2800.0,
            cable_type="AC",
            note="Östra 400 kV-ledningarna SE2 -> SE3",
        ),
        PhysicalCable(
            id="snitt4_ac",
            name="Snitt 4 Stamnät (400 kV AC)",
            from_zone="SE3",
            to_zone="SE4",
            max_export_mw=4200.0,
            max_import_mw=3200.0,
            cable_type="AC",
            note="Ordinarie växelströmsnät mellan SE3 och SE4",
        ),
        PhysicalCable(
            id="sydvastlanken",
            name="SydVästlänken (HVDC)",
            from_zone="SE3",
            to_zone="SE4",
            max_export_mw=1200.0,
            max_import_mw=1200.0,
            cable_type="HVDC",
            note="Likströmslänk Närke (SE3) -> Skåne (SE4)",
        ),
        # --- UTLANDSKABLAR FRÅN SE3 ---
        PhysicalCable(
            id="fennoskan_1",
            name="Fenno-Skan 1 (SE3-FI)",
            from_zone="SE3",
            to_zone="FI",
            max_export_mw=400.0,
            max_import_mw=400.0,
            cable_type="HVDC",
        ),
        PhysicalCable(
            id="fennoskan_2",
            name="Fenno-Skan 2 (SE3-FI)",
            from_zone="SE3",
            to_zone="FI",
            max_export_mw=800.0,
            max_import_mw=800.0,
            cable_type="HVDC",
        ),
        PhysicalCable(
            id="kontiskan_1",
            name="Konti-Skan 1 (SE3-DK1)",
            from_zone="SE3",
            to_zone="DK1",
            max_export_mw=355.0,
            max_import_mw=355.0,
            cable_type="HVDC",
        ),
        PhysicalCable(
            id="kontiskan_2",
            name="Konti-Skan 2 (SE3-DK1)",
            from_zone="SE3",
            to_zone="DK1",
            max_export_mw=360.0,
            max_import_mw=360.0,
            cable_type="HVDC",
        ),
        PhysicalCable(
            id="hasle_no1",
            name="Hasle-snittet (SE3-NO1)",
            from_zone="SE3",
            to_zone="NO1",
            max_export_mw=2145.0,
            max_import_mw=2095.0,
            cable_type="AC",
        ),
        # --- UTLANDSKABLAR FRÅN SE4 ---
        PhysicalCable(
            id="baltic_cable",
            name="Baltic Cable (SE4-DE)",
            from_zone="SE4",
            to_zone="DE",
            max_export_mw=600.0,
            max_import_mw=600.0,
            cable_type="HVDC",
        ),
        PhysicalCable(
            id="swepol",
            name="SwePol Link (SE4-PL)",
            from_zone="SE4",
            to_zone="PL",
            max_export_mw=600.0,
            max_import_mw=600.0,
            cable_type="HVDC",
        ),
        PhysicalCable(
            id="nordbalt",
            name="NordBalt (SE4-LT)",
            from_zone="SE4",
            to_zone="LT",
            max_export_mw=700.0,
            max_import_mw=700.0,
            cable_type="HVDC",
        ),
        PhysicalCable(
            id="oresund_dk2",
            name="Öresundsförbindelsen (SE4-DK2)",
            from_zone="SE4",
            to_zone="DK2",
            max_export_mw=1300.0,
            max_import_mw=1700.0,
            cable_type="AC",
        ),
    ]
    return PowerGrid(cables=cables)
