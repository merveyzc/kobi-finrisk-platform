import os
from dotenv import load_dotenv
from sqlalchemy import Column, Date, Float, Integer, String, UniqueConstraint, create_engine
from sqlalchemy.dialects.postgresql import JSONB, insert as pg_insert
from sqlalchemy.orm import declarative_base, sessionmaker

load_dotenv()

# 1. .env içindeki "DATABASE_URL" değişkenini oku (yoksa varsayılan adresi kullan)
DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+psycopg://finrisk:finrisk123@localhost:5432/finrisk_db",
)

engine = create_engine(DATABASE_URL)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


class FxRateRecord(Base):
    __tablename__ = "fx_rates"
    # 2. Aynı gün aynı paritenin tekrar eklenmesini engelle (currency_pair + captured_at)
    __table_args__ = (
        UniqueConstraint("currency_pair", "captured_at", name="uq_fx_pair_date"),
    )

    id = Column(Integer, primary_key=True, index=True)
    source = Column(String, nullable=False, default="TCMB_TODAY_XML")
    currency_pair = Column(String, nullable=False)
    # 3. Alış ve satış kurları ondalıklı sayı (Float), tarih ise Date tipinde olmalı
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
    # 4. Ham fatura verisini denetlenebilirlik için PostgreSQL JSONB sütununda tut
    raw_payload = Column(JSONB, nullable=True)


def init_db():
    """Tanımlı tüm tabloları PostgreSQL üzerinde oluşturur."""
    # 5. Base.metadata.create_all metoduna yukarıdaki engine bağlantısını ver
    Base.metadata.create_all(bind=engine)


def get_db():
    """FastAPI uç noktaları için veritabanı oturumu açar ve iş bitince kapatır."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def upsert_fx_rates(db, fx_models: list):
    """Pydantic FxRate listesini PostgreSQL'e Upsert eder (varsa günceller)."""
    if not fx_models:
        return

    rows = [rate.model_dump() for rate in fx_models]

    # 6. pg_insert(FxRateRecord).values(...) içine rows listesini ver
    stmt = pg_insert(FxRateRecord).values(rows)
    stmt = stmt.on_conflict_do_update(
        index_elements=["currency_pair", "captured_at"],
        set_={
            "buying_rate": stmt.excluded.buying_rate,
            # 7. Çakışma olursa selling_rate alanını da yeni gelen değerle güncelle
            "selling_rate": stmt.excluded.selling_rate,
        },
    )
    db.execute(stmt)
    # 8. Değişikliği veritabanına kalıcı olarak işle (commit)
    db.commit()

def upsert_market_rates(db, market_models: list):
    """Pydantic MarketRate listesini PostgreSQL'e Upsert eder (varsa günceller)."""
    if not market_models:
        return

    rows = [rate.model_dump() for rate in market_models]

    # 1. pg_insert içine faiz tablosunun model sınıfını yaz
    stmt = pg_insert(MarketRateRecord).values(rows)
    stmt = stmt.on_conflict_do_update(
        # 2. MarketRateRecord tablosundaki benzersiz iki sütundan ikincisini yaz
        index_elements=["series_code", "observed_at"],
        set_={
            # 3. Çakışma olursa value sütununu yeni gelen değerle güncelle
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
    """Ayrıştırılmış veya inceleme gerektiren faturayı JSONB ham verisiyle kaydeder."""
    data = parsed_data or {}

    record = InvoiceRecord(
        invoice_no=data.get("invoice_no"),
        counterparty=data.get("counterparty"),
        issue_date=data.get("issue_date"),
        due_date=data.get("due_date"),
        amount=data.get("amount"),
        currency=data.get("currency", "TRY"),
        parse_status=parse_status,
        validation_note=validation_note,
        # 4. Kaynak dosya adını fonksiyon parametresinden al
        source_file=source_file,
        # 5. Ham fatura verisini (JSONB) fonksiyon parametresinden al
        raw_payload=raw_payload,
    )
    # 6. Yeni kaydı oturuma ekle (add)
    db.add(record)
    # 7. Değişikliği veritabanına kalıcı olarak işle (commit)
    db.commit()
    db.refresh(record)
    return record

if __name__ == "__main__":
    # Hızlı test: Tabloları kur ve mevcut normalizer çıktısını canlı Upsert et
    from src.external_data.tcmb_fx_client import fetch_tcmb_fx_rates
    from src.normalizer.rates_normalizer import normalize_fx_rates

    init_db()
    temiz_kurlar = normalize_fx_rates(fetch_tcmb_fx_rates())

    db = SessionLocal()
    try:
        upsert_fx_rates(db, temiz_kurlar)
        kayit_sayisi = db.query(FxRateRecord).count()
        print(f"Basarili! fx_rates tablosundaki toplam kayit: {kayit_sayisi}")
    finally:
        db.close()