"""What can be bought (founder C6a/C6e). Prices come from the admin settings, never from code.

The product ids are the ones to create in Google Play (and RevenueCat). Play subscriptions are a product with
a `monthly` base plan and a 7-day free-trial offer; RevenueCat reports them as `<product id>:<base plan>`, so
`product_for()` ignores everything after the colon.
"""

from dataclasses import dataclass
from typing import Literal

from app.content.settings import PlanSettings

Kind = Literal["subscription", "pack"]


@dataclass(frozen=True)
class Product:
    id: str
    kind: Kind
    name: str
    # A subscription switches on a plan; a pack adds credits.
    plan: str | None = None
    credit: str | None = None
    quantity: int = 0

    def price(self, settings: PlanSettings) -> int:
        """In rupees, GST included."""
        return {
            CHANAKYA_MONTHLY: settings.price_chanakya_monthly,
            MUN_MONTHLY: settings.price_mun_monthly,
            MUN_3_PACK: settings.price_mun_3_pack,
            PRO_FEEDBACK_5_PACK: settings.price_pro_feedback_5_pack,
        }[self.id]

    def price_line(self, settings: PlanSettings, trial_days: int) -> str:
        """The full price, always with the trial (C14): "7 days free, then ₹250 a month. Cancel anytime."."""
        price = self.price(settings)
        if self.kind == "pack":
            return f"₹{price}, one time. No renewal."
        if trial_days:
            return f"{trial_days} days free, then ₹{price} a month. Cancel anytime."
        return f"₹{price} a month. Cancel anytime."


CHANAKYA_MONTHLY = "sym_chanakya_monthly"
MUN_MONTHLY = "sym_mun_monthly"
MUN_3_PACK = "sym_mun_3pack"
PRO_FEEDBACK_5_PACK = "sym_pro_feedback_5pack"

PRODUCTS: dict[str, Product] = {
    item.id: item
    for item in (
        Product(CHANAKYA_MONTHLY, "subscription", "Chanakya Unlimited", plan="chanakya"),
        Product(MUN_MONTHLY, "subscription", "MUN Plan", plan="mun"),
        Product(MUN_3_PACK, "pack", "MUN 3-session pack", credit="mun_session", quantity=3),
        Product(PRO_FEEDBACK_5_PACK, "pack", "Pro feedback 5-pack", credit="pro_feedback", quantity=5),
    )
}


def product_for(store_id: str | None) -> Product | None:
    if not store_id:
        return None
    return PRODUCTS.get(store_id.split(":", 1)[0])
