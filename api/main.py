"""
API del core bancario simulado.
Expone el "AS400" (librería BANCOLIB) con nombres de campo modernos,
como lo haría la capa de integración (ESB / API Gateway) de un banco.
"""
import hmac
import os
from datetime import datetime
from decimal import Decimal
from typing import Literal, Optional

import psycopg
from psycopg.rows import dict_row
from fastapi import Depends, FastAPI, Header, HTTPException, Query
from pydantic import BaseModel, Field

DSN = os.environ["DATABASE_URL"]
API_KEY = os.environ["API_KEY"]  # sin valor por defecto: si falta, el servicio no arranca

app = FastAPI(title="Core Bancario Simulado (estilo AS400)", version="1.0")


def db():
    return psycopg.connect(DSN, row_factory=dict_row, options="-c search_path=bancolib")


def auth(x_api_key: str = Header(...)):
    if not hmac.compare_digest(x_api_key.encode(), API_KEY.encode()):
        raise HTTPException(401, "API key inválida")


def fecha(col: str) -> str:
    """Convierte NUMERIC AAAAMMDD a fecha ISO dentro del SQL."""
    return f"to_date({col}::text, 'YYYYMMDD')"


# ---------------------------------------------------------------- Clientes
@app.get("/clientes/{cliente_id}/productos", dependencies=[Depends(auth)])
def productos_cliente(cliente_id: int):
    with db() as c:
        return c.execute(f"""
            SELECT trim(a.ctnum) AS numero, trim(p.prcod) AS codigo_producto,
                   trim(p.prdesc) AS producto, trim(p.prtipo) AS tipo, a.ctmon AS moneda,
                   a.ctsdis AS saldo_disponible, a.ctscon AS saldo_contable,
                   a.ctcupo AS cupo, a.ctdeud AS deuda, a.ctest AS estado,
                   {fecha('a.ctfape')} AS fecha_apertura
            FROM ctamae a JOIN prdmae p ON p.prcod = a.ctprd
            WHERE a.ctcli = %s ORDER BY p.prtipo, a.ctnum
        """, (cliente_id,)).fetchall()


@app.get("/clientes/{tipo_doc}/{num_doc}", dependencies=[Depends(auth)])
def cliente_por_documento(tipo_doc: str, num_doc: str):
    with db() as c:
        row = c.execute(f"""
            SELECT clnum AS cliente_id, trim(cltdoc) AS tipo_doc, trim(clndoc) AS num_doc,
                   trim(clnom) AS nombres, trim(clape) AS apellidos,
                   {fecha('clfnac')} AS fecha_nacimiento, trim(clsegm) AS segmento,
                   clest AS estado, {fecha('clfalt')} AS fecha_alta
            FROM climae WHERE cltdoc = %s AND trim(clndoc) = %s
        """, (tipo_doc.upper(), num_doc)).fetchone()
    if not row:
        raise HTTPException(404, "Cliente no encontrado")
    return row


# ---------------------------------------------------------------- Cuentas
@app.get("/cuentas/{numero}/saldo", dependencies=[Depends(auth)])
def saldo(numero: str):
    with db() as c:
        row = c.execute("""
            SELECT trim(ctnum) AS numero, ctmon AS moneda, ctsdis AS saldo_disponible,
                   ctscon AS saldo_contable, ctcupo AS cupo, ctdeud AS deuda, ctest AS estado
            FROM ctamae WHERE ctnum = %s
        """, (numero,)).fetchone()
    if not row:
        raise HTTPException(404, "Cuenta no encontrada")
    return row


@app.get("/cuentas/{numero}/movimientos", dependencies=[Depends(auth)])
def movimientos(
    numero: str,
    desde: Optional[str] = Query(None, description="AAAA-MM-DD"),
    hasta: Optional[str] = Query(None, description="AAAA-MM-DD"),
    limite: int = Query(50, le=500),
):
    filtros, params = ["mvcta = %s"], [numero]
    if desde:
        filtros.append("mvfec >= %s"); params.append(int(desde.replace("-", "")))
    if hasta:
        filtros.append("mvfec <= %s"); params.append(int(hasta.replace("-", "")))
    params.append(limite)
    with db() as c:
        return c.execute(f"""
            SELECT mvseq AS id, {fecha('mvfec')} AS fecha, lpad(mvhor::text, 6, '0') AS hora,
                   mvcod AS codigo, mvdc AS tipo, mvval AS valor, mvsdo AS saldo_posterior,
                   trim(mvdesc) AS descripcion, trim(mvref) AS referencia, mvcan AS canal
            FROM movhis WHERE {' AND '.join(filtros)}
            ORDER BY mvfec DESC, mvhor DESC LIMIT %s
        """, params).fetchall()


# ---------------------------------------------------------------- Pagos
@app.get("/cuentas/{numero}/pagos", dependencies=[Depends(auth)])
def pagos_cuenta(numero: str, limite: int = Query(50, le=500)):
    with db() as c:
        return c.execute(f"""
            SELECT pgid AS id, pgtipo AS tipo, trim(pgdest) AS destino, pgval AS valor,
                   pgest AS estado, {fecha('pgfec')} AS fecha, trim(pgref) AS referencia,
                   trim(pgdesc) AS descripcion
            FROM pagmae WHERE pgcta = %s ORDER BY pgfec DESC, pghor DESC LIMIT %s
        """, (numero, limite)).fetchall()


class PagoIn(BaseModel):
    cuenta_origen: str = Field(..., max_length=16)
    tipo: Literal["BRB", "PSE", "ACH", "SVP"]
    destino: str = Field(..., max_length=34)
    valor: Decimal = Field(..., gt=0, max_digits=15, decimal_places=2)
    descripcion: str = Field("", max_length=40)


@app.post("/pagos", status_code=201, dependencies=[Depends(auth)])
def crear_pago(p: PagoIn):
    """Débito transaccional: bloquea la cuenta, valida saldo, registra movimiento y pago."""
    ahora = datetime.now()
    fec, hor = int(ahora.strftime("%Y%m%d")), int(ahora.strftime("%H%M%S"))
    ref = "PG" + ahora.strftime("%Y%m%d%H%M%S%f")[:18]
    with db() as c:  # commit al salir; rollback si hay excepción
        cta = c.execute(
            "SELECT ctsdis, ctscon, ctest, ctprd FROM ctamae WHERE ctnum = %s FOR UPDATE",
            (p.cuenta_origen,),
        ).fetchone()
        if not cta:
            raise HTTPException(404, "Cuenta no encontrada")
        if cta["ctest"] != "A":
            raise HTTPException(422, f"Cuenta no activa (estado {cta['ctest']})")
        if cta["ctprd"].strip() not in ("AH01", "AH02", "CC01"):
            raise HTTPException(422, "Producto no permite pagos")
        if cta["ctsdis"] < p.valor:
            raise HTTPException(422, "Fondos insuficientes")

        nuevo_disp = cta["ctsdis"] - p.valor
        nuevo_cont = cta["ctscon"] - p.valor
        c.execute("UPDATE ctamae SET ctsdis = %s, ctscon = %s WHERE ctnum = %s",
                  (nuevo_disp, nuevo_cont, p.cuenta_origen))
        desc = (p.descripcion or f"PAGO {p.tipo} {p.destino}")[:40].upper()
        c.execute("""
            INSERT INTO movhis (mvcta, mvfec, mvhor, mvcod, mvdc, mvval, mvsdo, mvdesc, mvref, mvcan)
            VALUES (%s, %s, %s, 'PSP', 'D', %s, %s, %s, %s, 'APP')
        """, (p.cuenta_origen, fec, hor, p.valor, nuevo_cont, desc, ref))
        pago = c.execute("""
            INSERT INTO pagmae (pgcta, pgtipo, pgdest, pgval, pgest, pgfec, pghor, pgref, pgdesc)
            VALUES (%s, %s, %s, %s, 'A', %s, %s, %s, %s) RETURNING pgid
        """, (p.cuenta_origen, p.tipo, p.destino, p.valor, fec, hor, ref, desc)).fetchone()

    return {"id": pago["pgid"], "referencia": ref, "estado": "A", "saldo_disponible": nuevo_disp}


@app.get("/health")
def health():
    with db() as c:
        c.execute("SELECT 1")
    return {"status": "ok"}
