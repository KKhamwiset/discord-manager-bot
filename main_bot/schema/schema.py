from dataclasses import dataclass


@dataclass
class InjectPayload:
    card_id: str
    captcha: str
    birthday: str = ""
    date: str = "date3m"
    start_date: str | None = None
    end_date: str | None = None

    def to_dict(self):
        return {
            "Cont": "Cont",
            "card_id": self.card_id,
            "birthday": self.birthday,
            "date": self.date,
            "START_DATE": self.start_date,
            "END_DATE": self.end_date,
            "checkword": self.captcha,
            "thisPage": 1,
        }
