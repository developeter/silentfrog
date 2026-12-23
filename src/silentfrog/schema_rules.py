"""What Google requires and recommends for the structured data types we audit.

Only a missing *required* property is an error: it keeps the block out of rich
results. Recommended properties are suggestions. Source: the per-type guides
under developers.google.com/search/docs/appearance/structured-data (read
2026-12), which list no required property for Article and Organization.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import Any

AUDITED_TYPES = {
    "breadcrumblist": "BreadcrumbList",
    "product": "Product",
    "article": "Article",
    "faqpage": "FAQPage",
    "organization": "Organization",
    "localbusiness": "LocalBusiness",
    "person": "Person",
    "howto": "HowTo",
    "website": "WebSite",
    "recipe": "Recipe",
    "event": "Event",
    "videoobject": "VideoObject",
    "jobposting": "JobPosting",
    "softwareapplication": "SoftwareApplication",
}

# schema.org subtypes follow the rules of the type they specialise.
_SUBTYPES = {
    "article": "newsarticle blogposting",
    "organization": (
        "airline collegeoruniversity consortium corporation educationalorganization elementaryschool "
        "governmentorganization highschool medicalorganization middleschool musicgroup newsmediaorganization ngo "
        "onlinebusiness onlinestore performinggroup preschool researchorganization school sportsorganization "
        "sportsteam"
    ),
    "localbusiness": (
        "accountingservice amusementpark animalshelter artgallery attorney autobodyshop autodealer automotivebusiness "
        "autopartsstore autorental autorepair autowash bakery bankorcreditunion barorpub beautysalon bedandbreakfast "
        "bikestore bookstore bowlingalley brewery cafeorcoffeeshop campground casino childcare clothingstore "
        "computerstore conveniencestore dayspa dentist departmentstore distillery drycleaningorlaundry electrician "
        "electronicsstore employmentagency entertainmentbusiness exercisegym fastfoodrestaurant financialservice "
        "florist foodestablishment furniturestore gardenstore gasstation generalcontractor golfcourse grocerystore "
        "hairsalon hardwarestore healthandbeautybusiness healthclub hobbyshop homeandconstructionbusiness "
        "homegoodsstore hospital hostel hotel housepainter hvacbusiness icecreamshop insuranceagency jewelrystore "
        "legalservice liquorstore locksmith lodgingbusiness medicalbusiness medicalclinic mensclothingstore "
        "mobilephonestore motel motorcycledealer motorcyclerepair movietheater movingcompany musicstore nailsalon "
        "nightclub notary officeequipmentstore optician outletstore petstore pharmacy physician plumber "
        "professionalservice publicswimmingpool realestateagent resort restaurant roofingcontractor selfstorage "
        "shoestore shoppingcenter skiresort sportinggoodsstore sportsactivitylocation sportsclub stadiumorarena store "
        "tattooparlor tenniscomplex tireshop touristinformationcenter toystore travelagency veterinarycare "
        "wholesalestore winery"
    ),
    "event": (
        "businessevent childrensevent comedyevent danceevent educationevent exhibitionevent festival foodevent "
        "literaryevent musicevent saleevent screeningevent socialevent sportsevent theaterevent visualartsevent"
    ),
    "softwareapplication": "mobileapplication webapplication",
}
_AUDITED_BY_TYPE = {
    **{key: key for key in AUDITED_TYPES},
    **{subtype: parent for parent, names in _SUBTYPES.items() for subtype in names.split()},
}

_RECOMMENDED = {
    "article": ("headline", "image", "datePublished", "author"),
    "organization": ("name", "url", "logo"),
    "localbusiness": ("telephone", "url", "openingHoursSpecification"),
    "website": ("name", "url"),
    "recipe": ("author", "datePublished", "description", "recipeIngredient", "recipeInstructions", "totalTime"),
    "event": ("description", "endDate", "eventStatus", "image", "offers", "organizer", "performer"),
    "videoobject": ("description", "duration"),
    "jobposting": ("baseSalary", "employmentType", "validThrough"),
    "softwareapplication": ("applicationCategory", "operatingSystem"),
}
_NO_RICH_RESULT = "Google no longer shows a rich result for this type; the markup still describes the page"
_TYPE_NOTES = {
    "faqpage": _NO_RICH_RESULT,
    "howto": _NO_RICH_RESULT,
    "event": "Google shows event results only in some countries, and not for online-only events",
}
# A review names the product it is about; that mention is not the product's own markup.
_MENTION_PARENTS = {"Review", "CriticReview", "UserReview", "AggregateRating", "Offer"}
_MENTIONED_TYPES = {"product", "localbusiness", "recipe", "event", "videoobject", "softwareapplication"}
_REFERENCE_KEYS = {"@id", "@type", "@context"}


def as_entries(value: Any) -> list[Any]:
    """JSON-LD allows one value or a list wherever several are possible."""
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def type_names(raw_type: Any) -> list[str]:
    """Bare type names: ``https://schema.org/Product`` -> ``Product``."""
    texts = (part.strip() for part in as_entries(raw_type) if isinstance(part, str))
    names = (text.rsplit("#", 1)[-1].rsplit("/", 1)[-1] for text in texts)
    return [name.strip() for name in names if name.strip()]


def audited_type(raw_type: Any) -> str:
    """Key in :data:`AUDITED_TYPES` whose rules apply, or ``""``."""
    return next(
        (_AUDITED_BY_TYPE[name.lower()] for name in type_names(raw_type) if name.lower() in _AUDITED_BY_TYPE), ""
    )


def is_mention(block: Mapping[str, Any]) -> bool:
    """Item named inside a review or an offer, where Google only asks for its name."""
    return block.get("_schema_nested_in") in _MENTION_PARENTS and audited_type(block.get("@type")) in _MENTIONED_TYPES


def _is_reference(obj: Mapping[str, Any]) -> bool:
    """``{"@type": "Person", "@id": "#ann"}`` points to a block described elsewhere."""
    return "@id" in obj and all(key in _REFERENCE_KEYS or key.startswith("_") for key in obj)


def _filled(value: Any) -> bool:
    """A price of 0 is a value; an empty string, list or object is not."""
    return value is not None and value not in ("", [], {})


def _missing(obj: Mapping[str, Any], names: Iterable[str]) -> list[str]:
    return [f"missing {name}" for name in names if not _filled(obj.get(name))]


def _breadcrumb_entry_errors(index: int, entry: Any, is_last: bool) -> list[str]:
    where = f"itemListElement[{index}]"
    if not isinstance(entry, Mapping):
        return [f"{where} is not an object"]
    target = entry.get("item") or entry.get("itemId") or entry.get("url")
    name = entry.get("name")
    if isinstance(target, Mapping):  # item: {"@id": ..., "name": ...}
        name = name or target.get("name")
        target = target.get("@id") or target.get("url")
    checks = [
        ("position" not in entry, "missing position"),
        (not name, "missing name"),
        (not target and not is_last, "missing item url"),  # the last item is the page itself
    ]
    return [f"{where} {message}" for failed, message in checks if failed]


def _breadcrumb_errors(obj: Mapping[str, Any]) -> list[str]:
    entries = as_entries(obj.get("itemListElement"))
    if not entries:
        return ["missing itemListElement"]
    return [
        error
        for index, entry in enumerate(entries, start=1)
        for error in _breadcrumb_entry_errors(index, entry, is_last=index == len(entries))
    ]


def _has_price(offer: Any) -> bool:
    if not isinstance(offer, Mapping):
        return False
    sources = [offer, *(spec for spec in as_entries(offer.get("priceSpecification")) if isinstance(spec, Mapping))]
    return any(_filled(source.get(key)) for source in sources for key in ("price", "lowPrice", "minPrice"))


def _product_errors(obj: Mapping[str, Any]) -> list[str]:
    errors = _missing(obj, ("name",))
    if not any(_filled(obj.get(key)) for key in ("offers", "review", "aggregateRating")):
        return [*errors, "missing offers, review or aggregateRating"]
    offers = as_entries(obj.get("offers"))
    unresolved = any(isinstance(offer, Mapping) and _is_reference(offer) for offer in offers)
    if offers and not unresolved and not any(_has_price(offer) for offer in offers):
        errors.append("missing offers.price")
    return errors


def _is_locatable(place: Any) -> bool:
    if not isinstance(place, Mapping):
        return False
    return _is_reference(place) or _filled(place.get("address")) or "VirtualLocation" in type_names(place.get("@type"))


def _location_errors(obj: Mapping[str, Any]) -> list[str]:
    places = as_entries(obj.get("location"))
    if not places:
        return ["missing location"]
    return [] if any(_is_locatable(place) for place in places) else ["missing location.address"]


def _job_posting_errors(obj: Mapping[str, Any]) -> list[str]:
    errors = _missing(obj, ("title", "description", "datePosted", "hiringOrganization"))
    if _filled(obj.get("jobLocation")) or _filled(obj.get("applicantLocationRequirements")):
        return errors
    return [*errors, "missing jobLocation (or applicantLocationRequirements for remote jobs)"]


def _software_errors(obj: Mapping[str, Any]) -> list[str]:
    errors = _missing(obj, ("name",))
    offers = as_entries(obj.get("offers"))
    if not any(_has_price(offer) or (isinstance(offer, Mapping) and _is_reference(offer)) for offer in offers):
        errors.append("missing offers.price (0 for a free app)")
    rated = _filled(obj.get("aggregateRating")) or _filled(obj.get("review"))
    return errors if rated else [*errors, "missing aggregateRating or review"]


def _faq_entry_errors(index: int, entry: Any) -> list[str]:
    where = f"mainEntity[{index}]"
    if not isinstance(entry, Mapping):
        return [f"{where} is not an object"]
    errors = [] if entry.get("name") else [f"{where} missing name"]
    answer = entry.get("acceptedAnswer")
    if not isinstance(answer, Mapping):
        return [*errors, f"{where} missing acceptedAnswer"]
    return errors if answer.get("text") else [*errors, f"{where} missing acceptedAnswer.text"]


def _faq_errors(obj: Mapping[str, Any]) -> list[str]:
    entries = as_entries(obj.get("mainEntity"))
    if not entries:
        return ["missing mainEntity"]
    return [error for index, entry in enumerate(entries, start=1) for error in _faq_entry_errors(index, entry)]


def _how_to_step_errors(index: int, step: Any) -> list[str]:
    if isinstance(step, str) and step.strip():
        return []
    if not isinstance(step, Mapping):
        return [f"step[{index}] is not an object"]
    has_content = any(step.get(key) for key in ("text", "name", "itemListElement"))
    return [] if has_content else [f"step[{index}] missing text or name"]


def _how_to_errors(obj: Mapping[str, Any]) -> list[str]:
    steps = as_entries(obj.get("step"))
    if not steps:
        return _missing(obj, ("name", "step"))
    return [
        *_missing(obj, ("name",)),
        *(error for index, step in enumerate(steps, start=1) for error in _how_to_step_errors(index, step)),
    ]


_REQUIRED: dict[str, Callable[[Mapping[str, Any]], list[str]]] = {
    "breadcrumblist": _breadcrumb_errors,
    "product": _product_errors,
    "faqpage": _faq_errors,
    "localbusiness": lambda obj: _missing(obj, ("name", "address")),
    "person": lambda obj: _missing(obj, ("name",)),
    "howto": _how_to_errors,
    "recipe": lambda obj: _missing(obj, ("name", "image")),
    "event": lambda obj: [*_missing(obj, ("name", "startDate")), *_location_errors(obj)],
    "videoobject": lambda obj: _missing(obj, ("name", "thumbnailUrl", "uploadDate")),
    "jobposting": _job_posting_errors,
    "softwareapplication": _software_errors,
}


def required_errors(obj: Mapping[str, Any]) -> list[str]:
    """Problems that keep this block out of rich results."""
    check = _REQUIRED.get(audited_type(obj.get("@type")))
    return check(obj) if check and not _is_reference(obj) and not is_mention(obj) else []


def recommendations(obj: Mapping[str, Any]) -> list[str]:
    """Optional improvements and notes for this block; never a defect."""
    key = audited_type(obj.get("@type"))
    if _is_reference(obj):
        return []
    absent = [name for name in _RECOMMENDED.get(key, ()) if not _filled(obj.get(name))]
    notes = [f"Recommended: {', '.join(absent)}"] if absent else []
    return [*notes, _TYPE_NOTES[key]] if key in _TYPE_NOTES else notes


__all__ = [
    "AUDITED_TYPES",
    "as_entries",
    "audited_type",
    "is_mention",
    "recommendations",
    "required_errors",
    "type_names",
]
