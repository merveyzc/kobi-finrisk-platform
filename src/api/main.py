from pathlib import Path
import shutil
from typing import Optional
from fastapi import BackgroundTasks, Depends, FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from src.db.database import (
    FxRateRecord,
    InvoiceRecord,
    MarketRateRecord,
    SessionLocal,
    get_db,
    init_db,
    save_invoice_record,
)

UPLOAD_DIR = Path("data/raw")
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="KOBI FinRisk API")

# Frontend ekibinin (Streamlit / React) API'ye rahatça istek atabilmesi için CORS ayarı
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
def on_startup():
    init_db()


class SimulationRequest(BaseModel):
    fx_shock_pct: float = Field(default=0.0, description="Kur artisi yuzdesi (orn. 20)")
    interest_shock_bps: float = Field(default=0.0, description="Faiz artisi baz puan (orn. 500)")
    payment_delay_days: int = Field(default=0, ge=0, description="Tahsilat gecikme gunu")


class InvoiceReviewUpdate(BaseModel):
    invoice_no: Optional[str] = None
    counterparty: Optional[str] = None
    amount: Optional[float] = None
    currency: Optional[str] = None
    parse_status: Optional[str] = None
    validation_note: Optional[str] = None


def _process_uploaded_invoice(saved_path: Path):
    """
    Arka plan görevi: document_parser kulvarı main'e eklendiğinde burada çağrılacak.
    Şimdilik yüklenen her dosyayı ham meta verisiyle 'needs_review' olarak kaydeder.
    """
    db = SessionLocal()
    try:
        save_invoice_record(
            db=db,
            # 1. Kaydedilen dosyanın sadece adını (saved_path.name) gönder
            source_file=saved_path.name,
            raw_payload={
                "filename": saved_path.name,
                "size_bytes": saved_path.stat().st_size,
            },
            parse_status="needs_review",
            validation_note="document_parser entegrasyonu bekleniyor",
        )
    finally:
        # 2. Arka plan işi bitince veritabanı oturumunu kapat
        db.close()


@app.get("/health")
def health_check():
    return {"status": "ok"}


@app.get("/rates/latest")
def get_latest_rates(
    currency_pair: Optional[str] = None,
    db: Session = Depends(get_db),
):
    fx_query = db.query(FxRateRecord)
    if currency_pair:
        # 3. Pariteyi büyük harfe çevirip (.upper()) filtrele (örn. usd/try -> USD/TRY)
        fx_query = fx_query.filter(FxRateRecord.currency_pair == currency_pair.upper())

    fx_rows = fx_query.order_by(FxRateRecord.captured_at.desc()).limit(10).all()
    market_rows = (
        db.query(MarketRateRecord)
        .order_by(MarketRateRecord.observed_at.desc())
        .limit(10)
        .all()
    )
    return {
        "fx_rates": fx_rows,
        "market_rates": market_rows,
    }


@app.post("/invoices/upload")
def upload_invoice(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
):
    allowed_extensions = {".xlsx", ".xml", ".pdf"}
    suffix = Path(file.filename).suffix.lower()

    if suffix not in allowed_extensions:
        raise HTTPException(status_code=400, detail="Sadece .xlsx, .xml veya .pdf yuklenebilir")

    saved_path = UPLOAD_DIR / file.filename
    with saved_path.open("wb") as buffer:
        shutil.copyfileobj(file.file, buffer)

    background_tasks.add_task(_process_uploaded_invoice, saved_path)

    return {
        "message": "Dosya yuklendi ve arka planda veritabanina kaydediliyor",
        "source_file": file.filename,
    }


@app.get("/invoices")
def list_invoices(
    parse_status: Optional[str] = None,
    db: Session = Depends(get_db),
):
    query = db.query(InvoiceRecord)
    if parse_status:
        # 4. Sadece istenen parse_status değerine sahip faturaları filtrele
        query = query.filter(InvoiceRecord.parse_status == parse_status)
    return query.order_by(InvoiceRecord.id.desc()).all()


@app.get("/invoices/{invoice_id}")
def get_invoice_detail(invoice_id: int, db: Session = Depends(get_db)):
    invoice = db.query(InvoiceRecord).filter(InvoiceRecord.id == invoice_id).first()
    if not invoice:
        # 5. Kayıt bulunamadığında standart HTTP "Not Found" durum kodunu (404) fırlat
        raise HTTPException(status_code=404, detail="Fatura bulunamadi")
    return invoice


@app.patch("/invoices/{invoice_id}")
def update_invoice_review(
    invoice_id: int,
    payload: InvoiceReviewUpdate,
    db: Session = Depends(get_db),
):
    invoice = db.query(InvoiceRecord).filter(InvoiceRecord.id == invoice_id).first()
    if not invoice:
        raise HTTPException(status_code=404, detail="Fatura bulunamadi")

    # 6. Sadece kullanıcının gönderdiği alanları al (exclude_unset=True)
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(invoice, field, value)

    # 7. Güncellemeyi veritabanına kalıcı olarak işle (commit)
    db.commit()
    db.refresh(invoice)
    return invoice


@app.get("/risk-score")
def get_risk_score_mock():
    """risk_engine kulvarı bitene kadar arayüz ekibi için geçici sözleşme yanıtı."""
    return {
        "altman_z_double_prime": 2.15,
        "risk_zone": "grey",
        "ccc_days": 54.0,
        "is_mock": True,
    }


@app.post("/simulate")
def run_simulation_mock(payload: SimulationRequest):
    """risk_engine kulvarı bitene kadar stres testi geçici yanıtı."""
    projected_z = round(2.15 - (payload.fx_shock_pct * 0.02) - (payload.payment_delay_days * 0.01), 2)
    return {
        "input": payload.model_dump(),
        "projected_altman_z": projected_z,
        "risk_zone": "distress" if projected_z < 1.1 else "grey",
        "is_mock": True,
    }