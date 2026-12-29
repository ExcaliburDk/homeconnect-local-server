"""English display translations and grouping for BSH Home Connect program identifiers."""

from __future__ import annotations

import re
from typing import Dict, Optional, Tuple

PROGRAM_LABELS: Dict[str, str] = {
    # Heating modes & cleaning
    "HotAir": "Hot Air (4D / Fan)",
    "HotAirEco": "Hot Air Eco",
    "HotAirGrilling": "Hot Air Grilling",
    "TopBottomHeating": "Top & Bottom Heating",
    "TopBottomHeatingEco": "Top & Bottom Heating Eco",
    "BottomHeating": "Bottom Heating",
    "GrillLargeArea": "Grill (Large Area)",
    "GrillSmallArea": "Grill (Small Area)",
    "PizzaSetting": "Pizza Setting",
    "SlowCook": "Slow Cook",
    "KeepWarm": "Keep Warm",
    "PreheatOvenware": "Preheat Ovenware",
    "FrozenHeatupSpecial": "CoolStart / Frozen Food",
    "Pyrolysis": "Pyrolysis Self-Cleaning",
    "IntensiveHeat": "Intensive Heat",
    "CirculatingAir": "Circulating Air",
    "Defrost": "Defrost",
    "SabbathMode": "Sabbath Mode",
    "DoughProving": "Dough Proving",
    "Drying": "Drying",
    # German BSH Dish program identifiers (from FeatureMapping.xml)
    "AufbackbroetchenOderBaguette": "Bake-off Rolls / Baguette",
    "AufbackbroetchenOderBaguette2": "Bake-off Rolls / Baguette (2)",
    "AuflaufPikantFrischGegarteZutaten": "Savoury Bake (Cooked Ingredients)",
    "AuflaufSuessFrisch": "Sweet Bake (Fresh)",
    "BabyputeUngefuellt": "Young Turkey (Unstuffed)",
    "BackofenkartoffelnGanz": "Baked Potatoes (Whole)",
    "Baiser": "Meringue",
    "Baklava": "Baklava",
    "Biskuitrolle": "Swiss Roll",
    "Biskuittorte": "Sponge Cake",
    "Blaetterteiggebaeck": "Puff Pastry",
    "Boerek": "Borek",
    "Brandteiggebaeck": "Choux Pastry",
    "BrezelnTeiglinge": "Pretzels (Dough Pieces)",
    "Broetchen": "Bread Rolls",
    "BroetchenFrisch": "Bread Rolls (Fresh)",
    "BroetchenSuessFrisch": "Sweet Rolls (Fresh)",
    "Cannelloni": "Cannelloni",
    "Ciabatta": "Ciabatta",
    "CroissantsTeiglinge": "Croissants (Dough Pieces)",
    "EintopfMitFleisch": "Meat Stew",
    "EintopfMitGemuese": "Vegetable Stew",
    "Empanada": "Empanada",
    "EnteGefuellt": "Roast Duck (Stuffed)",
    "EnteUngefuellt": "Roast Duck (Unstuffed)",
    "Entenbrust": "Duck Breast",
    "FischGanz": "Whole Fish",
    "FischfiletDuensten": "Steamed Fish Fillet",
    "FischfiletUeberbacken": "Baked Fish Fillet (Au Gratin)",
    "Fischstaebchen": "Fish Fingers",
    "Fladenbrot": "Flatbread",
    "Flammkuchen": "Tarte Flambee",
    "FleischscheibenInSosseZBSchnitzeltopf": "Meat Slices in Sauce (Schnitzel Pot)",
    "Gaensebrust": "Goose Breast",
    "Gaensekeulen": "Goose Legs",
    "GansGefuellt": "Roast Goose (Stuffed)",
    "GansUngefuellt": "Roast Goose (Unstuffed)",
    "GebackeneKartoffelnHalbiert": "Baked Potatoes (Halved)",
    "GemueseGratinieren": "Vegetable Gratin",
    "Gulasch": "Goulash",
    "HackbratenAusFrischemHackfleisch": "Meatloaf (Fresh Mince)",
    "HaehnchenGefuellt": "Roast Chicken (Stuffed)",
    "HaehnchenHalbiert": "Half Chicken",
    "HaehnchenSticksNuggets": "Chicken Sticks / Nuggets",
    "HaehnchenUngefuellt": "Roast Chicken (Unstuffed)",
    "Haehnchenbrust": "Chicken Breast",
    "Haehnchenteile": "Chicken Portions",
    "HefeGugelhupf": "Yeast Bundt Cake",
    "HefekuchenMitSaftigemBelag": "Yeast Cake (Moist Topping)",
    "HefekuchenMitTrockenemBelag": "Yeast Cake (Dry Topping)",
    "Hefeteiggebaeck": "Yeast Dough Pastry",
    "HefezopfHefekranz": "Braided Yeast Bread / Wreath",
    "HirschkeuleOhneKnochen": "Venison Haunch (Boneless)",
    "KalbsOssoBuco": "Veal Osso Buco",
    "KalbsbratenDurchwachsen": "Veal Roast (Marbled)",
    "KalbsbratenMager": "Veal Roast (Lean)",
    "KalbsbrustGefuellt": "Veal Breast (Stuffed)",
    "Kalbshaxe": "Veal Knuckle",
    "Kalbsruecken": "Veal Saddle",
    "KaninchenGanz": "Whole Rabbit",
    "KartoffelRoesti": "Potato Rosti",
    "KartoffelgratinRoheZutaten4CmHoch": "Potato Gratin (Raw Slices, 4 cm)",
    "KartoffeltaschenGefuellt": "Stuffed Potato Pockets",
    "Kroketten": "Potato Croquettes",
    "LammkeuleMitKnochenDurchgegart": "Leg of Lamb (Bone-In, Well Done)",
    "LammkeuleOhneKnochenDurchgegart": "Leg of Lamb (Boneless, Well Done)",
    "LammkeuleOhneKnochenMedium": "Leg of Lamb (Boneless, Medium)",
    "Lasagne": "Lasagne",
    "LasagneFrisch": "Lasagne (Fresh)",
    "Makronen": "Macaroons",
    "MiniPizzen": "Mini Pizzas",
    "MuerbeteigbodenBlindbacken": "Shortcrust Pastry Base (Blind Baking)",
    "Muerbeteiggebaeck": "Shortcrust Pastry",
    "MuerbeteigkuchenMitSaftigemBelag": "Shortcrust Cake (Moist Topping)",
    "Muffins": "Muffins",
    "ObstOderQuarktorteMitMuerbeteigboden": "Fruit / Cheesecake (Shortcrust Base)",
    "ObstkuchenAusRuehrteigFein": "Fine Sponge Fruit Cake",
    "Pavlova": "Pavlova",
    "Piroggen": "Pierogi / Pirozhki",
    "PizzaBaguette": "Pizza Baguette",
    "PizzaFrischAufBackblech": "Fresh Pizza (Baking Tray)",
    "PizzaFrischDuennerBodenInPizzaform": "Fresh Pizza (Thin Crust in Pan)",
    "PizzaGekuehlt": "Chilled Pizza",
    "PizzaMitDickemBoden1Stueck": "Thick-Crust Pizza (1 Piece)",
    "PizzaMitDuennemBoden1Stueck": "Thin-Crust Pizza (1 Piece)",
    "Plaetzchen": "Cookies / Biscuits",
    "Plundergebaeck": "Danish Pastry",
    "PommesFrites": "French Fries",
    "PotatoeWedges": "Potato Wedges",
    "PoulardeUngefuellt": "Roast Poularde (Unstuffed)",
    "Putenbrust": "Turkey Breast",
    "Putenrollbraten": "Rolled Turkey Roast",
    "QuicheTarte": "Quiche / Tart",
    "RehkeuleOhneKnochen": "Venison Leg (Boneless)",
    "RehrueckenMitKnochen": "Saddle of Venison (Bone-In)",
    "RinderfiletMedium": "Beef Fillet (Medium)",
    "Rinderrouladen": "Beef Roulades",
    "Rinderschmorbraten": "Braised Beef Roast",
    "RoastbeefEnglisch": "Roast Beef (Rare)",
    "RoastbeefMedium": "Roast Beef (Medium)",
    "RuehrkuchenEinfach": "Simple Sponge Cake",
    "RuehrkuchenMitSaftigemBelag": "Sponge Cake (Moist Topping)",
    "RuehrkuchenMitTrockenemBelag": "Sponge Cake (Dry Topping)",
    "SchweinebratenMitKrusteZBSchulter": "Pork Roast with Crackling (Shoulder)",
    "SchweinekotelettbratenMitKnochen": "Pork Loin Roast (Bone-In)",
    "Schweinelendenbraten": "Pork Tenderloin Roast",
    "SchweinenackenbratenOhneKnochen": "Pork Neck Roast (Boneless)",
    "Schweinerollbraten": "Rolled Pork Roast",
    "Schweinshaxe": "Pork Knuckle",
    "SkandinavischerWeihnachtsschinken": "Scandinavian Christmas Ham",
    "SouffleInPortionsformen": "Souffle (Individual Ramekins)",
    "Spritzgebaeck": "Piped Shortbread Biscuits",
    "StrudelSuess": "Sweet Strudel",
    "Tarte": "Tart",
    "TintenfischringePaniert": "Breaded Calamari Rings",
    "TortenbodenAusMuerbeteig": "Shortcrust Tart Base",
    "TortenbodenAusRuehrteig": "Sponge Cake Base",
    "WeissbrotAufBackblech": "White Bread (Baking Tray)",
    "WeissbrotInKastenform": "White Bread (Loaf Tin)",
    "WeizenbrotWeizenmischbrotAufBackblech": "Wheat / Mixed Bread (Baking Tray)",
    "WeizenbrotWeizenmischbrotInKastenform": "Wheat / Mixed Bread (Loaf Tin)",
    "Wildschweinbraten": "Wild Boar Roast",
}


def classify_program(feature_name: str) -> Tuple[int, str, str]:
    """Return (sort_priority, group_label, variant_suffix) for a program feature name."""
    if ".HeatingMode." in feature_name:
        return (0, "Heating Modes", "")
    if ".Cleaning." in feature_name:
        return (1, "Cleaning", "")
    if ".Dish.Automatic." in feature_name:
        return (2, "Automatic Dishes", " (Auto)")
    if ".Dish.Meatprobe." in feature_name:
        return (3, "Meatprobe Dishes", " (Meatprobe)")
    if ".Dish.Recommendation." in feature_name or ".Dish." in feature_name:
        return (4, "Dish Presets", " (Preset)")
    return (1, "Programs", "")


def translate_program_name(value: Optional[str]) -> str:
    """Translate a full program path or raw leaf key into a clean English label."""
    if not value:
        return ""
    raw = str(value).strip()
    leaf = raw.split(".")[-1]
    base = PROGRAM_LABELS.get(leaf)
    if base is None:
        base = re.sub(r"([a-z])([A-Z])", r"\1 \2", leaf)
        base = re.sub(r"([A-Za-z])(\d+)", r"\1 \2", base).strip()
    _, _, suffix = classify_program(raw)
    if suffix and "." in raw and suffix not in base:
        return f"{base}{suffix}"
    return base
