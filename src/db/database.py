import os
from dotenv import load_dotenv
from sqlalchemy import Column, Date, Float, Integer, String, UniqueConstraint, create_engine
from sqlalchemy.dialects.postgresql import JSONB, insert as pg_insert
from sqlalchemy.orm import declarative_base, sessionmaker

load_dotenv()

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+psycopg://finrisk:finrisk123@localhost:5432/finrisk_db",
)

engine = create_engine(DATABASE_URL)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


class FxRateRecord(Base):
    __tablename__ = "fx_rates"
    __table_args__ = (
        UniqueConstraint("currency_pair", "captured_at", name="uq_fx_pair_date"),
    )

    id = Column(Integer, primary_key=True, index=True)
    source = Column(String, nullable=False, default="TCMB_TODAY_XML")
    currency_pair = Column(String, nullable=False)
    buying_rate = Column(Float, nullable=False)
    selling_rate = Column(Float, nullable=False)
    captured_at = Column(Date, nullable=False)


class MarketRateRecord(Base):
    __tablename__ = "market_rates"
    __table_args__ = (
        UniqueConstraint("series_code", "observed_at", name="uq_market_series_date"),
    )

    id = Column(Integer, primary_key=True, index=True)
    source = Column(String, nullable=False, default="TCMB_EVDS")
    series_code = Column(String, nullable=False)
    value = Column(Float, nullable=False)
    observed_at = Column(Date, nullable=False)


class InvoiceRecord(Base):
    __tablename__ = "invoices"

    id = Column(Integer, primary_key=True, index=True)
    invoice_no = Column(String, nullable=True, index=True)
    counterparty = Column(String, nullable=True)
    issue_date = Column(Date, nullable=True)
    due_date = Column(Date, nullable=True)
    amount = Column(Float, nullable=True)
    currency = Column(String, nullable=False, default="TRY")
    parse_status = Column(String, nullable=False, default="needs_review")
    validation_note = Column(String, nullable=True)
    source_file = Column(String, nullable=False)
    raw_payload = Column(JSONB, nullable=True)


def init_db():
    Base.metadata.create_all(bind=engine)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def upsert_fx_rates(db, fx_models: list):
    if not fx_models:
        return

    rows = [rate.model_dump() for rate in fx_models]

    stmt = pg_insert(FxRateRecord).values(rows)
    stmt = stmt.on_conflict_do_update(
        index_elements=["currency_pair", "captured_at"],
        set_={
            "buying_rate": stmt.excluded.buying_rate,
            "selling_rate": stmt.excluded.selling_rate,
        },
    )
    db.execute(stmt)
    db.commit()

def upsert_market_rates(db, market_models: list):
    if not market_models:
        return

    rows = [rate.model_dump() for rate in market_models]

    stmt = pg_insert(MarketRateRecord).values(rows)
    stmt = stmt.on_conflict_do_update(
        index_elements=["series_code", "observed_at"],
        set_={
            "value": stmt.excluded.value,
        },
    )
    db.execute(stmt)
    db.commit()


def save_invoice_record(
    db,
    source_file: str,
    parsed_data: dict = None,
    raw_payload: dict = None,
    parse_status: str = "needs_review",
    validation_note: str = None,
):
    data = parsed_data or {}

    record = InvoiceRecord(
        invoice_no=data.get("invoice_no"),
        counterparty=data.get("counterparty"),
        issue_date=data.get("issue_date"),
        due_date=data.get("due_date"),
        amount=data.get("amount"),
        currency=data.get("currency") or "TRY",
        parse_status=parse_status,
        validation_note=validation_note,
        source_file=source_file,
        raw_payload=raw_payload,
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    return record

if __name__ == "__main__":
    from src.external_data.tcmb_fx_client import fetch_tcmb_fx_rates
    from src.normalizer.rates_normalizer import normalize_fx_rates

    init_db()
    normalized_rates = normalize_fx_rates(fetch_tcmb_fx_rates())

    db = SessionLocal()
    try:
        upsert_fx_rates(db, normalized_rates)
        record_count = db.query(FxRateRecord).count()
        print(f"Basarılı! fx_rates tablosundaki toplam kayıt: {record_count}")
    finally:
        db.close()