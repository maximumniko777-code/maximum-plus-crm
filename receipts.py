import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, UploadFile
from pydantic import BaseModel, Field


def _optional_row(query):
    """Return one row safely when a Supabase maybe-single query has no result."""
    response = query.limit(1).execute()
    if response is None:
        return None
    data = getattr(response, "data", None)
    if isinstance(data, list):
        return data[0] if data else None
    return data


def _is_utf8_text(content: bytes) -> bool:
    try:
        content.decode("utf-8-sig")
        return True
    except UnicodeDecodeError:
        return False


def build_receipts_router(db, auth_client):
    router = APIRouter()
    bucket = "crm-receipts"
    allowed_roles = {"owner", "manager", "master"}

    def current_receipt_user(authorization: Optional[str] = Header(default=None)):
        if not authorization or not authorization.lower().startswith("bearer "):
            raise HTTPException(401, "Потрібен вхід у CRM")
        token = authorization.split(" ", 1)[1].strip()
        try:
            auth_user = auth_client.auth.get_user(token).user
        except Exception as exc:
            raise HTTPException(401, "Сесія недійсна або завершилась") from exc
        if not auth_user:
            raise HTTPException(401, "Користувача не знайдено")
        profile = _optional_row(db.table("crm_profiles").select("user_id,full_name,role,is_active").eq(
            "user_id", auth_user.id
        ).eq("is_active", True))
        if not profile or profile.get("role") not in allowed_roles:
            raise HTTPException(403, "Прихідні накладні доступні лише власнику або менеджеру CRM")
        return profile

    def require_invoice_editor(user):
        if user.get("role") not in {"owner", "manager"}:
            raise HTTPException(403, "Змінювати накладні може лише власник або менеджер")

    class ReceiptUpdate(BaseModel):
        supplier_name: Optional[str] = Field(default=None, max_length=250)
        invoice_number: Optional[str] = Field(default=None, max_length=120)
        invoice_date: Optional[str] = None
        total_amount: Optional[float] = Field(default=None, ge=0)
        notes: Optional[str] = Field(default=None, max_length=4000)
        ocr_text: Optional[str] = Field(default=None, max_length=100000)

    class ReceiptItemIn(BaseModel):
        line_no: int = Field(ge=1)
        product_id: Optional[str] = None
        product_name: str = Field(min_length=1, max_length=500)
        sku: Optional[str] = Field(default=None, max_length=120)
        barcode: Optional[str] = Field(default=None, max_length=120)
        quantity: float = Field(gt=0)
        unit: str = Field(default="шт.", max_length=40)
        unit_price: float = Field(ge=0)
        line_total: Optional[float] = Field(default=None, ge=0)

    class ReceiptItemUpdate(BaseModel):
        line_no: Optional[int] = Field(default=None, ge=1)
        product_id: Optional[str] = None
        product_name: Optional[str] = Field(default=None, min_length=1, max_length=500)
        sku: Optional[str] = Field(default=None, max_length=120)
        barcode: Optional[str] = Field(default=None, max_length=120)
        quantity: Optional[float] = Field(default=None, gt=0)
        unit: Optional[str] = Field(default=None, max_length=40)
        unit_price: Optional[float] = Field(default=None, ge=0)
        line_total: Optional[float] = Field(default=None, ge=0)

    def get_receipt(receipt_id):
        row = _optional_row(db.table("crm_receipts").select("*").eq("id", receipt_id))
        if not row:
            raise HTTPException(404, "Накладну не знайдено")
        return row

    def editable_receipt(receipt_id):
        row = get_receipt(receipt_id)
        if row["status"] not in {"draft", "review"}:
            raise HTTPException(409, "Підтверджену або відхилену накладну змінювати не можна")
        return row

    @router.get("/api/receipts")
    def list_receipts(user=Depends(current_receipt_user)):
        return db.table("crm_receipts").select(
            "id,supplier_name,invoice_number,invoice_date,total_amount,status,created_at,confirmed_at"
        ).order("created_at", desc=True).limit(300).execute().data or []

    @router.post("/api/receipts/upload")
    async def upload_receipt(
        file: UploadFile = File(...),
        supplier_name: str = Form(default=""),
        invoice_number: str = Form(default=""),
        invoice_date: str = Form(default=""),
        total_amount: str = Form(default=""),
        user=Depends(current_receipt_user),
    ):
        require_invoice_editor(user)
        content_type = (file.content_type or "").lower()
        allowed_types = {
            "image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp",
            "image/gif": ".gif", "application/pdf": ".pdf",
            "video/mp4": ".mp4", "video/webm": ".webm", "video/quicktime": ".mov",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
            "application/vnd.ms-excel": ".xls", "text/csv": ".csv", "text/plain": ".txt",
        }
        if content_type not in allowed_types:
            raise HTTPException(415, "Формат не підтримується. Дозволені фото, MP4/WEBM/MOV, PDF, DOCX, XLSX, XLS, CSV і TXT")
        content = await file.read(40 * 1024 * 1024 + 1)
        if not content or len(content) > 40 * 1024 * 1024:
            raise HTTPException(413, "Файл порожній або перевищує ліміт 40 МБ")
        signatures = {
            "image/jpeg": content.startswith(b"\xff\xd8\xff"),
            "image/png": content.startswith(b"\x89PNG\r\n\x1a\n"),
            "image/webp": len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP",
            "image/gif": content.startswith((b"GIF87a", b"GIF89a")),
            "application/pdf": content.startswith(b"%PDF-"),
            "video/mp4": len(content) >= 12 and content[4:8] == b"ftyp",
            "video/quicktime": len(content) >= 12 and content[4:8] == b"ftyp",
            "video/webm": content.startswith(b"\x1a\x45\xdf\xa3"),
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document": content.startswith(b"PK\x03\x04"),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": content.startswith(b"PK\x03\x04"),
            "application/vnd.ms-excel": content.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"),
            "text/csv": b"\x00" not in content and _is_utf8_text(content),
            "text/plain": b"\x00" not in content and _is_utf8_text(content),
        }
        if not signatures.get(content_type, False):
            raise HTTPException(415, "Вміст файлу не відповідає заявленому формату")
        suffix = allowed_types[content_type]
        object_path = f"{datetime.now(timezone.utc):%Y/%m}/{uuid.uuid4().hex}{suffix}"
        try:
            db.storage.from_(bucket).upload(
                object_path, content,
                file_options={"content-type": content_type, "upsert": "false"}
            )
            data = {
                "supplier_name": supplier_name.strip() or "Не визначено",
                "invoice_number": invoice_number.strip() or None,
                "invoice_date": invoice_date or None,
                "total_amount": float(total_amount) if total_amount.strip() else 0,
                "status": "review",
                "file_path": object_path,
                "original_filename": (file.filename or "накладна")[:255],
                "mime_type": content_type,
                "created_by": user["user_id"],
            }
            created = db.table("crm_receipts").insert(data).execute().data
            if not created:
                raise RuntimeError("Не вдалося створити картку накладної")
            return created[0]
        except HTTPException:
            raise
        except Exception as exc:
            try:
                db.storage.from_(bucket).remove([object_path])
            except Exception:
                pass
            if "crm_receipts_supplier_invoice_uidx" in str(exc) or "duplicate key" in str(exc).lower():
                raise HTTPException(409, "Накладна з таким постачальником і номером уже є в CRM") from exc
            raise HTTPException(500, "Не вдалося зберегти фото або картку накладної") from exc

    @router.get("/api/receipts/{receipt_id}")
    def receipt_detail(receipt_id: str, user=Depends(current_receipt_user)):
        receipt = get_receipt(receipt_id)
        receipt["items"] = db.table("crm_receipt_items").select("*").eq(
            "receipt_id", receipt_id
        ).order("line_no").execute().data or []
        return receipt

    @router.get("/api/receipts/{receipt_id}/file")
    def receipt_file(receipt_id: str, user=Depends(current_receipt_user)):
        receipt = get_receipt(receipt_id)
        try:
            result = db.storage.from_(bucket).create_signed_url(receipt["file_path"], 300)
            return {"url": result.get("signedURL") or result.get("signedUrl")}
        except Exception as exc:
            raise HTTPException(500, "Не вдалося відкрити оригінал накладної") from exc

    @router.patch("/api/receipts/{receipt_id}")
    def update_receipt(receipt_id: str, body: ReceiptUpdate, user=Depends(current_receipt_user)):
        require_invoice_editor(user)
        editable_receipt(receipt_id)
        data = body.model_dump(exclude_unset=True)
        if "supplier_name" in data:
            data["supplier_name"] = (data["supplier_name"] or "").strip() or "Не визначено"
        if "invoice_date" in data and data["invoice_date"] == "":
            data["invoice_date"] = None
        data["updated_at"] = datetime.now(timezone.utc).isoformat()
        return db.table("crm_receipts").update(data).eq("id", receipt_id).execute().data[0]

    @router.post("/api/receipts/{receipt_id}/items")
    def add_receipt_item(receipt_id: str, body: ReceiptItemIn, user=Depends(current_receipt_user)):
        require_invoice_editor(user)
        editable_receipt(receipt_id)
        data = body.model_dump()
        data["receipt_id"] = receipt_id
        data["line_total"] = round(data["quantity"] * data["unit_price"], 2)
        if data["product_id"]:
            product = _optional_row(db.table("crm_products").select("id,name,sku,barcode,is_active").eq(
                "id", data["product_id"]
            ))
            if not product or not product.get("is_active"):
                raise HTTPException(400, "Обраний товар не знайдено або він неактивний")
        return db.table("crm_receipt_items").insert(data).execute().data[0]

    @router.patch("/api/receipts/items/{item_id}")
    def update_receipt_item(item_id: str, body: ReceiptItemUpdate, user=Depends(current_receipt_user)):
        require_invoice_editor(user)
        item = _optional_row(db.table("crm_receipt_items").select("*").eq("id", item_id))
        if not item:
            raise HTTPException(404, "Рядок накладної не знайдено")
        editable_receipt(item["receipt_id"])
        data = body.model_dump(exclude_unset=True)
        if data.get("product_id"):
            product = _optional_row(db.table("crm_products").select("id,is_active").eq(
                "id", data["product_id"]
            ))
            if not product or not product.get("is_active"):
                raise HTTPException(400, "Обраний товар не знайдено або він неактивний")
        merged = {**item, **data}
        if {"quantity", "unit_price", "line_total"} & set(data):
            merged["line_total"] = round(float(merged["quantity"]) * float(merged["unit_price"]), 2)
            data["line_total"] = merged["line_total"]
        return db.table("crm_receipt_items").update(data).eq("id", item_id).execute().data[0]

    @router.delete("/api/receipts/items/{item_id}")
    def delete_receipt_item(item_id: str, user=Depends(current_receipt_user)):
        require_invoice_editor(user)
        item = _optional_row(db.table("crm_receipt_items").select("id,receipt_id").eq(
            "id", item_id
        ))
        if not item:
            raise HTTPException(404, "Рядок накладної не знайдено")
        editable_receipt(item["receipt_id"])
        db.table("crm_receipt_items").delete().eq("id", item_id).execute()
        return {"ok": True}

    @router.post("/api/receipts/{receipt_id}/confirm")
    def confirm_receipt(receipt_id: str, user=Depends(current_receipt_user)):
        if user.get("role") not in {"owner", "manager"}:
            raise HTTPException(403, "Підтверджувати прихід може лише власник або менеджер")
        try:
            result = db.rpc("crm_confirm_receipt", {
                "p_receipt_id": receipt_id,
                "p_confirmed_by": user["user_id"],
            }).execute()
            return {"ok": True, "receipt_id": receipt_id, "result": result.data}
        except Exception as exc:
            message = str(exc)
            if "ціле число" in message or "не знайдено" in message or "не можна" in message:
                raise HTTPException(409, message) from exc
            raise HTTPException(400, "Не вдалося провести накладну. Перевірте всі рядки та відповідність товарів.") from exc

    @router.post("/api/receipts/{receipt_id}/reject")
    def reject_receipt(receipt_id: str, user=Depends(current_receipt_user)):
        if user.get("role") not in {"owner", "manager"}:
            raise HTTPException(403, "Відхиляти накладні може лише власник або менеджер")
        row = editable_receipt(receipt_id)
        db.table("crm_receipts").update({
            "status": "rejected",
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }).eq("id", row["id"]).execute()
        return {"ok": True, "status": "rejected"}

    return router
