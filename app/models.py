"""Modelo de datos."""
import calendar
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (Boolean, Date, DateTime, ForeignKey, Integer, Numeric, String, Text,
                        UniqueConstraint)
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base

Dinero = Numeric(18, 2)
CERO = Decimal("0")


def fin_de_mes(periodo: str) -> date:
    """Último día de un periodo AAAA-MM."""
    anio, mes = int(periodo[:4]), int(periodo[5:7])
    return date(anio, mes, calendar.monthrange(anio, mes)[1])


class Config(Base):
    __tablename__ = "config"
    clave: Mapped[str] = mapped_column(String(60), primary_key=True)
    valor: Mapped[str | None] = mapped_column(Text)


class Cuenta(Base):
    """Cuenta del PUC. Las de nivel auxiliar (movimiento=True) reciben asientos."""
    __tablename__ = "cuentas"
    codigo: Mapped[str] = mapped_column(String(12), primary_key=True)
    nombre: Mapped[str] = mapped_column(String(120))
    naturaleza: Mapped[str] = mapped_column(String(1))  # D o C
    movimiento: Mapped[bool] = mapped_column(Boolean, default=False)
    activa: Mapped[bool] = mapped_column(Boolean, default=True)


class Tercero(Base):
    __tablename__ = "terceros"
    id: Mapped[int] = mapped_column(primary_key=True)
    tipo_doc: Mapped[str] = mapped_column(String(3), default="31")  # 31 NIT, 13 CC, 22 CE, 42 extranjero
    nit: Mapped[str] = mapped_column(String(20), unique=True)
    dv: Mapped[str | None] = mapped_column(String(1))
    nombre: Mapped[str] = mapped_column(String(200))
    primer_apellido: Mapped[str | None] = mapped_column(String(60))
    segundo_apellido: Mapped[str | None] = mapped_column(String(60))
    primer_nombre: Mapped[str | None] = mapped_column(String(60))
    otros_nombres: Mapped[str | None] = mapped_column(String(60))
    email: Mapped[str | None] = mapped_column(String(120))
    telefono: Mapped[str | None] = mapped_column(String(60))
    direccion: Mapped[str | None] = mapped_column(String(200))
    ciudad: Mapped[str | None] = mapped_column(String(80))
    cod_municipio: Mapped[str | None] = mapped_column(String(5))  # DIVIPOLA 5 dígitos
    pais: Mapped[str] = mapped_column(String(3), default="169")
    es_cliente: Mapped[bool] = mapped_column(Boolean, default=False)
    es_proveedor: Mapped[bool] = mapped_column(Boolean, default=False)
    es_empleado: Mapped[bool] = mapped_column(Boolean, default=False)
    aplica_reteiva: Mapped[bool] = mapped_column(Boolean, default=False)
    plazo_dias: Mapped[int] = mapped_column(Integer, default=30)
    # Honorarios mensuales fijos (retainer): el tablero avisa si en el mes no se le ha facturado.
    retainer_mensual: Mapped[Decimal | None] = mapped_column(Dinero)
    notas: Mapped[str | None] = mapped_column(Text)

    @property
    def cod_departamento(self):
        return self.cod_municipio[:2] if self.cod_municipio else None

    @property
    def nit_completo(self):
        return f"{self.nit}-{self.dv}" if self.dv else self.nit


class Banco(Base):
    __tablename__ = "bancos"
    id: Mapped[int] = mapped_column(primary_key=True)
    nombre: Mapped[str] = mapped_column(String(80))
    numero: Mapped[str | None] = mapped_column(String(40))
    tipo: Mapped[str | None] = mapped_column(String(30))
    cuenta: Mapped[str] = mapped_column(ForeignKey("cuentas.codigo"))
    activo: Mapped[bool] = mapped_column(Boolean, default=True)


class CategoriaGasto(Base):
    __tablename__ = "categorias_gasto"
    id: Mapped[int] = mapped_column(primary_key=True)
    nombre: Mapped[str] = mapped_column(String(80), unique=True)
    cuenta: Mapped[str] = mapped_column(ForeignKey("cuentas.codigo"))
    concepto_exogena: Mapped[str] = mapped_column(String(4), default="5016")
    palabras_clave: Mapped[str | None] = mapped_column(Text)  # separadas por coma, para clasificar XML
    # El IVA pagado en activos fijos no es descontable (art. 491 E.T.).
    iva_descontable_def: Mapped[bool] = mapped_column(Boolean, default=True)
    activa: Mapped[bool] = mapped_column(Boolean, default=True)


class Asiento(Base):
    __tablename__ = "asientos"
    __table_args__ = (UniqueConstraint("tipo", "numero"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    tipo: Mapped[str] = mapped_column(String(4))
    numero: Mapped[int] = mapped_column(Integer)
    fecha: Mapped[date] = mapped_column(Date, index=True)
    descripcion: Mapped[str] = mapped_column(String(250))
    tercero_id: Mapped[int | None] = mapped_column(ForeignKey("terceros.id"))
    origen: Mapped[str | None] = mapped_column(String(40), index=True)  # p.ej. "venta:12"
    creado: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    tercero: Mapped[Tercero | None] = relationship()
    lineas: Mapped[list["Movimiento"]] = relationship(
        back_populates="asiento", cascade="all, delete-orphan", order_by="Movimiento.id")

    @property
    def manual(self):
        return self.origen is None

    @property
    def total_debito(self):
        return sum((l.debito for l in self.lineas), CERO)


class Movimiento(Base):
    __tablename__ = "movimientos"
    id: Mapped[int] = mapped_column(primary_key=True)
    asiento_id: Mapped[int] = mapped_column(ForeignKey("asientos.id", ondelete="CASCADE"), index=True)
    cuenta: Mapped[str] = mapped_column(ForeignKey("cuentas.codigo"), index=True)
    tercero_id: Mapped[int | None] = mapped_column(ForeignKey("terceros.id"))
    descripcion: Mapped[str | None] = mapped_column(String(250))
    debito: Mapped[Decimal] = mapped_column(Dinero, default=CERO)
    credito: Mapped[Decimal] = mapped_column(Dinero, default=CERO)

    asiento: Mapped[Asiento] = relationship(back_populates="lineas")
    tercero: Mapped[Tercero | None] = relationship()
    cuenta_rel: Mapped[Cuenta] = relationship()


class Asunto(Base):
    """Caso, proceso o proyecto de un cliente: permite medir ingresos y gastos por asunto (rentabilidad)."""
    __tablename__ = "asuntos"
    id: Mapped[int] = mapped_column(primary_key=True)
    cliente_id: Mapped[int] = mapped_column(ForeignKey("terceros.id"))
    nombre: Mapped[str] = mapped_column(String(160))
    referencia: Mapped[str | None] = mapped_column(String(80))  # radicado, número de proceso, contrato
    estado: Mapped[str] = mapped_column(String(10), default="abierto")  # abierto | cerrado
    honorarios_pactados: Mapped[Decimal | None] = mapped_column(Dinero)
    notas: Mapped[str | None] = mapped_column(Text)
    creado: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    cliente: Mapped[Tercero] = relationship()


class Presupuesto(Base):
    """Valor anual presupuestado: clave 'ingresos' o 'categoria:<id>'."""
    __tablename__ = "presupuestos"
    id: Mapped[int] = mapped_column(primary_key=True)
    anio: Mapped[int] = mapped_column(Integer, index=True)
    clave: Mapped[str] = mapped_column(String(40))
    valor: Mapped[Decimal] = mapped_column(Dinero, default=CERO)
    __table_args__ = (UniqueConstraint("anio", "clave"),)


class Cotizacion(Base):
    """Propuesta de honorarios enviada a un cliente; al aceptarse se factura en el software de la DIAN."""
    __tablename__ = "cotizaciones"
    id: Mapped[int] = mapped_column(primary_key=True)
    numero: Mapped[str] = mapped_column(String(20), unique=True)
    fecha: Mapped[date] = mapped_column(Date, index=True)
    cliente_id: Mapped[int] = mapped_column(ForeignKey("terceros.id"))
    asunto_id: Mapped[int | None] = mapped_column(ForeignKey("asuntos.id"))
    titulo: Mapped[str] = mapped_column(String(200))
    validez_dias: Mapped[int] = mapped_column(Integer, default=30)
    estado: Mapped[str] = mapped_column(String(12), default="borrador")  # borrador|enviada|aceptada|rechazada|facturada
    condiciones: Mapped[str | None] = mapped_column(Text)
    notas: Mapped[str | None] = mapped_column(Text)
    factura_id: Mapped[int | None] = mapped_column(ForeignKey("documentos_venta.id"))
    enviada_el: Mapped[datetime | None] = mapped_column(DateTime)
    creado: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    cliente: Mapped[Tercero] = relationship()
    asunto: Mapped[Asunto | None] = relationship()
    lineas: Mapped[list["LineaCotizacion"]] = relationship(cascade="all, delete-orphan", order_by="LineaCotizacion.id")

    @property
    def subtotal(self):
        return sum((l.valor for l in self.lineas), CERO)

    @property
    def iva(self):
        return sum((l.iva for l in self.lineas), CERO)

    @property
    def total(self):
        return self.subtotal + self.iva

    @property
    def vence(self):
        from datetime import timedelta
        return self.fecha + timedelta(days=self.validez_dias or 0)


class LineaCotizacion(Base):
    __tablename__ = "lineas_cotizacion"
    id: Mapped[int] = mapped_column(primary_key=True)
    cotizacion_id: Mapped[int] = mapped_column(ForeignKey("cotizaciones.id", ondelete="CASCADE"))
    descripcion: Mapped[str] = mapped_column(Text)
    valor: Mapped[Decimal] = mapped_column(Dinero, default=CERO)
    iva_pct: Mapped[Decimal] = mapped_column(Numeric(5, 2), default=Decimal("19"))

    @property
    def iva(self):
        return (self.valor * (self.iva_pct or 0) / 100).quantize(Decimal("0.01"))


class DocumentoVenta(Base):
    """Factura de venta (FV), nota crédito (NC) o nota débito (ND) emitida."""
    __tablename__ = "documentos_venta"
    id: Mapped[int] = mapped_column(primary_key=True)
    tipo: Mapped[str] = mapped_column(String(2), default="FV")
    numero: Mapped[str] = mapped_column(String(40))
    cufe: Mapped[str | None] = mapped_column(String(120), unique=True)
    fecha: Mapped[date] = mapped_column(Date, index=True)
    vencimiento: Mapped[date | None] = mapped_column(Date)
    cliente_id: Mapped[int] = mapped_column(ForeignKey("terceros.id"))
    subtotal: Mapped[Decimal] = mapped_column(Dinero, default=CERO)  # antes de IVA y descuentos
    descuentos: Mapped[Decimal] = mapped_column(Dinero, default=CERO)
    base_gravada: Mapped[Decimal] = mapped_column(Dinero, default=CERO)
    iva: Mapped[Decimal] = mapped_column(Dinero, default=CERO)
    total: Mapped[Decimal] = mapped_column(Dinero, default=CERO)  # valor a pagar de la factura
    referencia_id: Mapped[int | None] = mapped_column(ForeignKey("documentos_venta.id"))  # NC/ND -> factura
    reteiva_aplica: Mapped[bool] = mapped_column(Boolean, default=False)
    reteiva_valor: Mapped[Decimal] = mapped_column(Dinero, default=CERO)
    reteiva_fecha: Mapped[date | None] = mapped_column(Date)
    # Solo NC: parte de la reteIVA de la factura afectada que esta nota reversa (proporcional al IVA que anula)
    reteiva_reversada: Mapped[Decimal] = mapped_column(Dinero, default=CERO)
    # Solo NC: fecha de esa reversión (la de la NC, o la de la retención si el cliente la practicó después)
    reteiva_reversada_fecha: Mapped[date | None] = mapped_column(Date)
    cert_recibido: Mapped[bool] = mapped_column(Boolean, default=False)
    cert_archivo: Mapped[str | None] = mapped_column(String(250))
    xml_archivo: Mapped[str | None] = mapped_column(String(250))
    pdf_archivo: Mapped[str | None] = mapped_column(String(250))
    notas: Mapped[str | None] = mapped_column(Text)
    anulada: Mapped[bool] = mapped_column(Boolean, default=False)
    asunto_id: Mapped[int | None] = mapped_column(ForeignKey("asuntos.id"))
    creado: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    cliente: Mapped[Tercero] = relationship()
    asunto: Mapped[Asunto | None] = relationship()
    referencia: Mapped["DocumentoVenta | None"] = relationship(remote_side=[id])
    lineas: Mapped[list["LineaVenta"]] = relationship(cascade="all, delete-orphan")
    aplicaciones: Mapped[list["AplicacionRecaudo"]] = relationship(back_populates="documento")
    cruces: Mapped[list["CruceAnticipo"]] = relationship(back_populates="documento")

    @property
    def fecha_reversion(self):
        """Solo NC: fecha en que cuenta la reteIVA que reversa."""
        return self.reteiva_reversada_fecha or self.fecha

    @property
    def signo(self):
        return -1 if self.tipo == "NC" else 1

    @hybrid_property
    def ingreso(self):
        return self.total - self.iva


class LineaVenta(Base):
    __tablename__ = "lineas_venta"
    id: Mapped[int] = mapped_column(primary_key=True)
    documento_id: Mapped[int] = mapped_column(ForeignKey("documentos_venta.id", ondelete="CASCADE"))
    descripcion: Mapped[str] = mapped_column(Text)
    cantidad: Mapped[Decimal] = mapped_column(Numeric(18, 4), default=Decimal(1))
    base: Mapped[Decimal] = mapped_column(Dinero, default=CERO)
    iva_pct: Mapped[Decimal] = mapped_column(Numeric(5, 2), default=CERO)
    iva: Mapped[Decimal] = mapped_column(Dinero, default=CERO)


class Recaudo(Base):
    """Pago recibido de un cliente; se aplica a una o varias facturas."""
    __tablename__ = "recaudos"
    id: Mapped[int] = mapped_column(primary_key=True)
    fecha: Mapped[date] = mapped_column(Date, index=True)
    cliente_id: Mapped[int] = mapped_column(ForeignKey("terceros.id"))
    banco_id: Mapped[int] = mapped_column(ForeignKey("bancos.id"))
    valor: Mapped[Decimal] = mapped_column(Dinero)
    medio_electronico: Mapped[bool] = mapped_column(Boolean, default=False)  # tarjeta/pasarela (art. 912 E.T.)
    referencia: Mapped[str | None] = mapped_column(String(80))
    notas: Mapped[str | None] = mapped_column(Text)
    soporte_archivo: Mapped[str | None] = mapped_column(String(250))

    cliente: Mapped[Tercero] = relationship()
    banco: Mapped[Banco] = relationship()
    aplicaciones: Mapped[list["AplicacionRecaudo"]] = relationship(
        back_populates="recaudo", cascade="all, delete-orphan")
    cruces: Mapped[list["CruceAnticipo"]] = relationship(back_populates="recaudo")

    @property
    def aplicado(self):
        return sum((a.valor for a in self.aplicaciones), CERO)

    @property
    def cruzado(self):
        """Parte del anticipo que se cruzó después con facturas (cada cruce con su propia fecha)."""
        return sum((c.valor for c in self.cruces), CERO)

    @property
    def anticipo_inicial(self):
        """Lo que quedó como anticipo (280505) en la fecha del recaudo."""
        return self.valor - self.aplicado

    @property
    def sin_aplicar(self):
        """Anticipo todavía disponible para cruzar con facturas."""
        return self.valor - self.aplicado - self.cruzado


class AplicacionRecaudo(Base):
    __tablename__ = "aplicaciones_recaudo"
    id: Mapped[int] = mapped_column(primary_key=True)
    recaudo_id: Mapped[int] = mapped_column(ForeignKey("recaudos.id", ondelete="CASCADE"))
    documento_id: Mapped[int] = mapped_column(ForeignKey("documentos_venta.id"))
    valor: Mapped[Decimal] = mapped_column(Dinero)

    recaudo: Mapped[Recaudo] = relationship(back_populates="aplicaciones")
    documento: Mapped[DocumentoVenta] = relationship(back_populates="aplicaciones")


class CruceAnticipo(Base):
    """Aplicación de un anticipo de cliente (lo que un recaudo dejó sin aplicar) a una factura. Es un documento propio,
    con la fecha del cruce: no modifica el recaudo ni el periodo en que se recibió el dinero."""
    __tablename__ = "cruces_anticipo"
    id: Mapped[int] = mapped_column(primary_key=True)
    fecha: Mapped[date] = mapped_column(Date, index=True)
    recaudo_id: Mapped[int] = mapped_column(ForeignKey("recaudos.id"))
    documento_id: Mapped[int] = mapped_column(ForeignKey("documentos_venta.id"))
    valor: Mapped[Decimal] = mapped_column(Dinero)
    notas: Mapped[str | None] = mapped_column(Text)
    creado: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    recaudo: Mapped[Recaudo] = relationship(back_populates="cruces")
    documento: Mapped[DocumentoVenta] = relationship(back_populates="cruces")


class OtroIngreso(Base):
    """Ingreso sin factura de venta: intereses de cuentas bancarias, reintegros, ingresos diversos.
    Entra directo al banco; si el banco descontó GMF u otros cargos, se registran como gasto bancario."""
    __tablename__ = "otros_ingresos"
    id: Mapped[int] = mapped_column(primary_key=True)
    fecha: Mapped[date] = mapped_column(Date, index=True)
    banco_id: Mapped[int] = mapped_column(ForeignKey("bancos.id"))
    cuenta: Mapped[str] = mapped_column(ForeignKey("cuentas.codigo"), default="421005")
    concepto: Mapped[str] = mapped_column(String(160))
    valor: Mapped[Decimal] = mapped_column(Dinero)            # ingreso bruto (lo que abona el banco)
    descuentos: Mapped[Decimal] = mapped_column(Dinero, default=CERO)  # GMF u otros cargos descontados
    tercero_id: Mapped[int | None] = mapped_column(ForeignKey("terceros.id"))  # quien paga (el banco), para la exógena
    referencia: Mapped[str | None] = mapped_column(String(80))
    notas: Mapped[str | None] = mapped_column(Text)
    soporte_archivo: Mapped[str | None] = mapped_column(String(250))
    creado: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    banco: Mapped[Banco] = relationship()
    tercero: Mapped[Tercero | None] = relationship()
    cuenta_rel: Mapped[Cuenta] = relationship()

    @property
    def neto(self):
        return self.valor - self.descuentos


class ContratoParticipacion(Base):
    """Contrato de cuentas en participación (arts. 507 a 514 C.Co.): el socio gestor factura al cliente a su
    nombre y certifica a la firma, como partícipe, la parte de los ingresos que le corresponde (art. 18 E.T.)."""
    __tablename__ = "contratos_participacion"
    id: Mapped[int] = mapped_column(primary_key=True)
    nombre: Mapped[str] = mapped_column(String(160))
    gestor_id: Mapped[int] = mapped_column(ForeignKey("terceros.id"))
    porcentaje: Mapped[Decimal | None] = mapped_column(Numeric(7, 4))  # participación pactada, para sugerir el valor
    fecha_inicio: Mapped[date | None] = mapped_column(Date)
    activo: Mapped[bool] = mapped_column(Boolean, default=True)
    notas: Mapped[str | None] = mapped_column(Text)
    soporte_archivo: Mapped[str | None] = mapped_column(String(250))
    # Quién firma por el gestor la certificación que genera el programa. Sin escribir, el espacio queda en blanco
    firma_representante: Mapped[str | None] = mapped_column(String(120))
    firma_representante_doc: Mapped[str | None] = mapped_column(String(40))
    firma_contador: Mapped[str | None] = mapped_column(String(120))
    firma_contador_tp: Mapped[str | None] = mapped_column(String(40))
    creado: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    gestor: Mapped[Tercero] = relationship()
    certificaciones: Mapped[list["CertificacionParticipacion"]] = relationship(back_populates="contrato")


class CertificacionParticipacion(Base):
    """Certificación del socio gestor: reconoce el ingreso de la firma sin factura de venta. No genera IVA (lo
    factura y declara el gestor) y hace parte de los ingresos brutos del SIMPLE."""
    __tablename__ = "certificaciones_participacion"
    id: Mapped[int] = mapped_column(primary_key=True)
    contrato_id: Mapped[int] = mapped_column(ForeignKey("contratos_participacion.id"))
    fecha: Mapped[date] = mapped_column(Date, index=True)          # fecha en que se reconoce el ingreso
    fecha_emision: Mapped[date | None] = mapped_column(Date)       # la del documento; informativa, ningún cálculo la usa
    periodo_desde: Mapped[date | None] = mapped_column(Date)
    periodo_hasta: Mapped[date | None] = mapped_column(Date)
    ingresos_contrato: Mapped[Decimal | None] = mapped_column(Dinero)  # lo que facturó el gestor en el periodo
    # Costos y gastos del contrato en el periodo: solo salen en el soporte que firma el gestor, ningún cálculo los usa
    costos_contrato: Mapped[Decimal | None] = mapped_column(Dinero)
    gastos_contrato: Mapped[Decimal | None] = mapped_column(Dinero)
    porcentaje: Mapped[Decimal | None] = mapped_column(Numeric(7, 4))
    valor: Mapped[Decimal] = mapped_column(Dinero)                  # ingreso certificado a favor de la firma
    referencia: Mapped[str | None] = mapped_column(String(80))
    notas: Mapped[str | None] = mapped_column(Text)
    soporte_archivo: Mapped[str | None] = mapped_column(String(250))
    # Reconocida al importar un Formulario 2593: el ingreso ya se declaró en el bimestre de la certificación. En base
    # caja cuenta en esa fecha y los pagos posteriores del gestor no se vuelven a sumar a los ingresos brutos.
    declarada_2593: Mapped[bool] = mapped_column(Boolean, default=False)
    # Retención en la fuente que el gestor le traslada: se propone para el renglón 50 del 2593, ningún cálculo la resta
    retencion: Mapped[Decimal | None] = mapped_column(Dinero)
    creado: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    contrato: Mapped[ContratoParticipacion] = relationship(back_populates="certificaciones")
    pagos: Mapped[list["PagoParticipacion"]] = relationship(back_populates="certificacion", cascade="all, delete-orphan",
                                                            order_by="PagoParticipacion.fecha")

    @property
    def cobrado(self):
        return sum((p.valor for p in self.pagos), CERO)

    @property
    def saldo(self):
        return self.valor - self.cobrado


class PagoParticipacion(Base):
    """Transferencia del socio gestor que paga (total o parcialmente) una certificación."""
    __tablename__ = "pagos_participacion"
    id: Mapped[int] = mapped_column(primary_key=True)
    certificacion_id: Mapped[int] = mapped_column(ForeignKey("certificaciones_participacion.id", ondelete="CASCADE"))
    fecha: Mapped[date] = mapped_column(Date, index=True)
    banco_id: Mapped[int] = mapped_column(ForeignKey("bancos.id"))
    valor: Mapped[Decimal] = mapped_column(Dinero)
    referencia: Mapped[str | None] = mapped_column(String(80))
    creado: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    certificacion: Mapped[CertificacionParticipacion] = relationship(back_populates="pagos")
    banco: Mapped[Banco] = relationship()


TIPOS_SOPORTE = {
    "FE": "Factura electrónica",
    "NC": "Nota crédito de proveedor",
    "DS": "Documento soporte",
    "CC": "Cuenta de cobro",
    "RE": "Recibo / tiquete",
    "OT": "Otro",
}


class PlanillaPila(Base):
    """Planilla Integrada de Liquidación de Aportes (PILA) pagada: aportes a seguridad social y parafiscales."""
    __tablename__ = "planillas_pila"
    id: Mapped[int] = mapped_column(primary_key=True)
    numero: Mapped[str] = mapped_column(String(20), unique=True)
    periodo_salud: Mapped[str] = mapped_column(String(7))      # AAAA-MM
    periodo_pension: Mapped[str] = mapped_column(String(7))    # AAAA-MM
    fecha: Mapped[date] = mapped_column(Date, index=True)      # fecha de pago
    banco_id: Mapped[int] = mapped_column(ForeignKey("bancos.id"))
    total: Mapped[Decimal] = mapped_column(Dinero)
    total_nomina: Mapped[Decimal] = mapped_column(Dinero, default=CERO)
    empleados: Mapped[int] = mapped_column(Integer, default=0)
    exonerado: Mapped[bool] = mapped_column(Boolean, default=True)
    detalle: Mapped[str | None] = mapped_column(Text)          # registros por cotizante (JSON): de aquí sale la nómina
    tipo: Mapped[str | None] = mapped_column(String(2))        # E empleados, N correcciones, I independientes…
    # Si los aportes del detalle suman lo pagado a cada administradora; si no, no se arma la nómina con él
    detalle_cuadra: Mapped[bool | None] = mapped_column(Boolean)
    # Dónde quedó el gasto del empleador: 'mes' (el último día del mes trabajado) o 'pago' (en la fecha de pago, porque
    # el año del mes trabajado ya estaba cerrado). Vacío: planilla de la 1.7.0 sin pasar al esquema de causación.
    causacion: Mapped[str | None] = mapped_column(String(4))
    archivo: Mapped[str | None] = mapped_column(String(250))
    creado: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    banco: Mapped[Banco] = relationship()
    lineas: Mapped[list["LineaPila"]] = relationship(back_populates="planilla", cascade="all, delete-orphan",
                                                     order_by="LineaPila.id")

    def suma(self, campo, subsistema=None):
        return sum((getattr(l, campo) for l in self.lineas if subsistema in (None, l.subsistema)), CERO)

    @property
    def empleador(self):
        return self.suma("empleador")

    @property
    def trabajador(self):
        return self.suma("trabajador")

    @property
    def mora(self):
        return self.suma("mora")

    @property
    def pension_empleador(self):
        return self.suma("empleador", "pension")

    @property
    def fecha_causacion(self):
        """Último día del mes trabajado (periodo de pensión)."""
        return fin_de_mes(self.periodo_pension)

    @property
    def cotizantes(self):
        import json
        try:
            return json.loads(self.detalle or "[]")
        except ValueError:
            return []


class LineaPila(Base):
    """Lo pagado a una administradora (EPS, AFP, ARL, caja, SENA…) en una PILA, repartido entre empleador y trabajador."""
    __tablename__ = "lineas_pila"
    id: Mapped[int] = mapped_column(primary_key=True)
    planilla_id: Mapped[int] = mapped_column(ForeignKey("planillas_pila.id", ondelete="CASCADE"))
    subsistema: Mapped[str] = mapped_column(String(10))   # salud | pension | arl | ccf | sena | icbf | esap | men
    codigo: Mapped[str | None] = mapped_column(String(20))
    tercero_id: Mapped[int | None] = mapped_column(ForeignKey("terceros.id"))
    nombre: Mapped[str] = mapped_column(String(120))
    cotizacion: Mapped[Decimal] = mapped_column(Dinero, default=CERO)
    empleador: Mapped[Decimal] = mapped_column(Dinero, default=CERO)
    trabajador: Mapped[Decimal] = mapped_column(Dinero, default=CERO)
    mora: Mapped[Decimal] = mapped_column(Dinero, default=CERO)
    # Aportes voluntarios a pensión incluidos en la línea (no van en el 5012). Vacío: planilla registrada antes de
    # que se guardara este dato
    voluntario: Mapped[Decimal | None] = mapped_column(Dinero)
    total: Mapped[Decimal] = mapped_column(Dinero, default=CERO)
    afiliados: Mapped[int] = mapped_column(Integer, default=0)

    planilla: Mapped[PlanillaPila] = relationship(back_populates="lineas")
    tercero: Mapped[Tercero | None] = relationship()


class Empleado(Base):
    """Trabajador dependiente. Se crea solo con la PILA (documento y nombre) o a mano."""
    __tablename__ = "empleados"
    id: Mapped[int] = mapped_column(primary_key=True)
    tercero_id: Mapped[int] = mapped_column(ForeignKey("terceros.id"), unique=True)
    salario: Mapped[Decimal] = mapped_column(Dinero, default=CERO)   # salario mensual (30 días)
    cargo: Mapped[str | None] = mapped_column(String(80))
    fecha_ingreso: Mapped[date | None] = mapped_column(Date)
    # Salario integral (art. 132 CST): los aportes se liquidan sobre el 70 %, así que el IBC no es el salario
    salario_integral: Mapped[bool] = mapped_column(Boolean, default=False)
    # Subsidio de transporte: el programa lo agrega a las nóminas nuevas de quien gana hasta dos mínimos
    con_auxilio: Mapped[bool] = mapped_column(Boolean, default=True)
    fecha_retiro: Mapped[date | None] = mapped_column(Date)    # hasta aquí se calculan sus prestaciones
    # Su aporte a pensión cuenta en el descuento del 2593 (art. 903, par. 4, E.T.)
    participa_actividad: Mapped[bool] = mapped_column(Boolean, default=True)
    activo: Mapped[bool] = mapped_column(Boolean, default=True)
    creado: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    tercero: Mapped[Tercero] = relationship()

    @property
    def nombre(self):
        return self.tercero.nombre

    @property
    def documento(self):
        return self.tercero.nit


CONCEPTOS_NOMINA = {  # clave: (nombre, cuenta, salarial)
    "auxilio_transporte": ("Subsidio de transporte", "510527", False),
    "vacaciones": ("Vacaciones compensadas en dinero", "510539", True),
    "prima": ("Prima de servicios", "510536", False),
    "cesantias": ("Cesantías", "510530", False),
    "intereses_cesantias": ("Intereses sobre cesantías", "510533", False),
    "bonificacion": ("Bonificación no salarial", "510548", False),
    "otro": ("Otro pago", "510595", False),
}

DESCUENTOS_NOMINA = {  # clave: (nombre, cuenta que se acredita)
    "retencion": ("Retención en la fuente por salarios", "236505"),
    "prestamo": ("Préstamo o anticipo que le hizo la empresa", "138095"),
    "tercero": ("Libranza, embargo o cuota para un tercero", "238095"),
    "otro": ("Otro descuento", "238095"),
}


class NominaEmpleado(Base):
    """Nómina de un empleado en un mes: el salario (tomado de la PILA o a mano), los pagos adicionales y los
    descuentos de salud y pensión del trabajador. Se causa al último día del mes y se paga desde un banco."""
    __tablename__ = "nominas"
    __table_args__ = (UniqueConstraint("empleado_id", "periodo"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    empleado_id: Mapped[int] = mapped_column(ForeignKey("empleados.id"))
    periodo: Mapped[str] = mapped_column(String(7), index=True)        # AAAA-MM: mes trabajado
    dias: Mapped[int] = mapped_column(Integer, default=30)
    salario: Mapped[Decimal] = mapped_column(Dinero, default=CERO)     # devengado del mes (IBC de la PILA)
    salud: Mapped[Decimal] = mapped_column(Dinero, default=CERO)       # descuento salud del trabajador
    pension: Mapped[Decimal] = mapped_column(Dinero, default=CERO)     # descuento pensión (y solidaridad)
    planilla_id: Mapped[int | None] = mapped_column(ForeignKey("planillas_pila.id", ondelete="SET NULL"))
    origen: Mapped[str | None] = mapped_column(String(6))              # 'manual' (creada antes de la PILA) o 'pila'
    previo: Mapped[str | None] = mapped_column(Text)                   # valores a mano antes de llegar la PILA (JSON)
    ajustada: Mapped[bool] = mapped_column(Boolean, default=False)     # el usuario cambió lo que dejó la PILA
    sin_auxilio: Mapped[bool] = mapped_column(Boolean, default=False)  # el usuario quitó el subsidio de este mes
    dias_sin_auxilio: Mapped[int] = mapped_column(Integer, default=0)  # vacaciones, incapacidad o licencia
    dias_vacaciones: Mapped[int | None] = mapped_column(Integer)       # disfrutadas; vacío: las que diga la PILA
    pago_fecha: Mapped[date | None] = mapped_column(Date)
    pago_banco_id: Mapped[int | None] = mapped_column(ForeignKey("bancos.id"))
    pago_valor: Mapped[Decimal | None] = mapped_column(Dinero)
    notas: Mapped[str | None] = mapped_column(Text)
    creado: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    empleado: Mapped[Empleado] = relationship()
    planilla: Mapped["PlanillaPila | None"] = relationship()
    pago_banco: Mapped[Banco | None] = relationship()
    lineas: Mapped[list["LineaNomina"]] = relationship(back_populates="nomina", cascade="all, delete-orphan",
                                                       order_by="LineaNomina.id")
    descuentos: Mapped[list["DescuentoNomina"]] = relationship(back_populates="nomina", cascade="all, delete-orphan",
                                                               order_by="DescuentoNomina.id")

    @property
    def dias_auxilio(self):
        """Días con subsidio de transporte: los del mes menos los de vacaciones, incapacidad o licencia."""
        return max((self.dias or 0) - (self.dias_sin_auxilio or 0), 0)

    @property
    def adicionales(self):
        return sum((l.valor for l in self.lineas), CERO)

    @property
    def devengado(self):
        return self.salario + self.adicionales

    @property
    def otros_descuentos(self):
        return sum((x.valor for x in self.descuentos), CERO)

    @property
    def deducciones(self):
        return self.salud + self.pension + self.otros_descuentos

    @property
    def neto(self):
        return self.devengado - self.deducciones

    @property
    def fecha(self):
        return fin_de_mes(self.periodo)


class LineaNomina(Base):
    """Pago adicional de un empleado en el mes: subsidio de transporte, vacaciones, prima, cesantías…"""
    __tablename__ = "lineas_nomina"
    id: Mapped[int] = mapped_column(primary_key=True)
    nomina_id: Mapped[int] = mapped_column(ForeignKey("nominas.id", ondelete="CASCADE"))
    concepto: Mapped[str] = mapped_column(String(20))
    descripcion: Mapped[str | None] = mapped_column(String(160))
    valor: Mapped[Decimal] = mapped_column(Dinero)
    automatica: Mapped[bool] = mapped_column(Boolean, default=False)   # la agregó el programa al crear la nómina

    nomina: Mapped[NominaEmpleado] = relationship(back_populates="lineas")

    @property
    def nombre(self):
        return self.descripcion or CONCEPTOS_NOMINA.get(self.concepto, ("Otro pago",))[0]


class DescuentoNomina(Base):
    """Descuento distinto de salud y pensión: retención en la fuente por salarios, préstamos, libranzas…"""
    __tablename__ = "descuentos_nomina"
    id: Mapped[int] = mapped_column(primary_key=True)
    nomina_id: Mapped[int] = mapped_column(ForeignKey("nominas.id", ondelete="CASCADE"))
    concepto: Mapped[str] = mapped_column(String(20))
    descripcion: Mapped[str | None] = mapped_column(String(160))
    valor: Mapped[Decimal] = mapped_column(Dinero)

    nomina: Mapped[NominaEmpleado] = relationship(back_populates="descuentos")

    @property
    def nombre(self):
        return self.descripcion or DESCUENTOS_NOMINA.get(self.concepto, ("Otro descuento",))[0]


class PagoPrestacion(Base):
    """Pago de una prestación social por fuera de la nómina del mes: cesantías al fondo, intereses, prima o vacaciones
    en dinero. Puede haber varios del mismo concepto y año (consignaciones mensuales, abonos)."""
    __tablename__ = "pagos_prestacion"
    id: Mapped[int] = mapped_column(primary_key=True)
    empleado_id: Mapped[int] = mapped_column(ForeignKey("empleados.id"))
    concepto: Mapped[str] = mapped_column(String(20))              # clave de CONCEPTOS_NOMINA
    anio: Mapped[int] = mapped_column(Integer, index=True)         # año al que corresponde, no el del pago
    semestre: Mapped[int | None] = mapped_column(Integer)          # solo la prima
    fecha: Mapped[date] = mapped_column(Date)
    banco_id: Mapped[int] = mapped_column(ForeignKey("bancos.id"))
    valor: Mapped[Decimal] = mapped_column(Dinero)
    fondo_id: Mapped[int | None] = mapped_column(ForeignKey("terceros.id"))  # cesantías: fondo donde se consignaron
    motivo: Mapped[str | None] = mapped_column(String(200))        # cesantías pagadas directamente al trabajador
    soporte_archivo: Mapped[str | None] = mapped_column(String(250))
    creado: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    empleado: Mapped[Empleado] = relationship()
    banco: Mapped[Banco] = relationship()
    fondo: Mapped[Tercero | None] = relationship()

    @property
    def nombre(self):
        nombre = CONCEPTOS_NOMINA.get(self.concepto, ("Prestación",))[0]
        return f"{nombre} {self.anio}" + (f", semestre {self.semestre}" if self.semestre else "")


class Gasto(Base):
    __tablename__ = "gastos"
    id: Mapped[int] = mapped_column(primary_key=True)
    tipo_soporte: Mapped[str] = mapped_column(String(2), default="FE")
    numero: Mapped[str | None] = mapped_column(String(60))
    cufe: Mapped[str | None] = mapped_column(String(120), unique=True)
    fecha: Mapped[date] = mapped_column(Date, index=True)
    vencimiento: Mapped[date | None] = mapped_column(Date)
    proveedor_id: Mapped[int | None] = mapped_column(ForeignKey("terceros.id"))
    categoria_id: Mapped[int] = mapped_column(ForeignKey("categorias_gasto.id"))
    descripcion: Mapped[str | None] = mapped_column(Text)
    subtotal: Mapped[Decimal] = mapped_column(Dinero, default=CERO)  # base antes de impuestos
    iva: Mapped[Decimal] = mapped_column(Dinero, default=CERO)
    iva_descontable: Mapped[bool] = mapped_column(Boolean, default=True)
    otros_impuestos: Mapped[Decimal] = mapped_column(Dinero, default=CERO)  # INC, etc. (mayor valor del gasto)
    total: Mapped[Decimal] = mapped_column(Dinero, default=CERO)
    forma_pago: Mapped[str] = mapped_column(String(10), default="contado")  # contado | credito
    cuenta_pago: Mapped[str | None] = mapped_column(ForeignKey("cuentas.codigo"))  # para contado
    xml_archivo: Mapped[str | None] = mapped_column(String(250))
    soporte_archivo: Mapped[str | None] = mapped_column(String(250))
    otros_soportes: Mapped[str | None] = mapped_column(Text)  # los que quedaron al unir dos gastos, uno por renglón
    origen: Mapped[str] = mapped_column(String(10), default="manual")  # manual | xml | correo | carpeta | banco
    revisado: Mapped[bool] = mapped_column(Boolean, default=True)
    recurrente: Mapped[bool] = mapped_column(Boolean, default=False)  # se espera cada mes (arriendo, internet…)
    vida_util_meses: Mapped[int | None] = mapped_column(Integer)  # solo activos fijos (cuentas 15xx)
    asunto_id: Mapped[int | None] = mapped_column(ForeignKey("asuntos.id"))  # a qué caso/cliente se imputa
    reembolsable: Mapped[bool] = mapped_column(Boolean, default=False)  # se le cobra al cliente
    reembolsado: Mapped[bool] = mapped_column(Boolean, default=False)   # ya se incluyó en una factura
    notas: Mapped[str | None] = mapped_column(Text)
    creado: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    antes_de_completar: Mapped[str | None] = mapped_column(Text)  # JSON: datos previos a unirle su factura electrónica

    proveedor: Mapped[Tercero | None] = relationship()
    categoria: Mapped[CategoriaGasto] = relationship()
    asunto: Mapped[Asunto | None] = relationship()
    referencia_id: Mapped[int | None] = mapped_column(ForeignKey("gastos.id"))  # NC de proveedor -> factura
    pagos: Mapped[list["PagoGasto"]] = relationship(back_populates="gasto", cascade="all, delete-orphan")
    referencia: Mapped["Gasto | None"] = relationship(remote_side="Gasto.id", foreign_keys=[referencia_id],
                                                      back_populates="notas_credito")
    notas_credito: Mapped[list["Gasto"]] = relationship(foreign_keys=[referencia_id], back_populates="referencia")

    @property
    def signo(self):
        return -1 if self.tipo_soporte == "NC" else 1

    @property
    def soportes_extra(self):
        return (self.otros_soportes or "").splitlines()

    def agregar_soportes(self, *rutas):
        """Archivos que acompañan al gasto: el primero es el soporte; los demás se conservan aparte."""
        todos = [x for x in dict.fromkeys([self.soporte_archivo, *self.soportes_extra, *rutas]) if x]
        self.soporte_archivo = todos[0] if todos else None
        self.otros_soportes = "\n".join(todos[1:]) or None

    def anotar(self, texto):
        """Agrega un renglón a las notas, si no estaba."""
        if texto not in (self.notas or "").splitlines():
            self.notas = f"{self.notas}\n{texto}" if self.notas else texto

    @property
    def iva_desc_valor(self):
        return self.iva if self.iva_descontable else CERO

    @property
    def pagado(self):
        if self.forma_pago == "contado" or self.tipo_soporte == "NC":
            return self.total
        return sum((p.valor for p in self.pagos), CERO)

    @property
    def saldo(self):
        # Solo las NC a crédito rebajan la cuenta por pagar (2205); la de contado es un reintegro al banco.
        if self.tipo_soporte == "NC":
            return CERO
        return self.total - self.pagado - sum((n.total for n in self.notas_credito if n.forma_pago == "credito"), CERO)

    def saldo_al(self, al):
        """Saldo por pagar a una fecha: total menos pagos y notas crédito a crédito asociadas hasta esa fecha (una
        sola fórmula para la pantalla del gasto, cuentas por pagar, flujo de caja y exógena 1009)."""
        if self.tipo_soporte == "NC" or self.forma_pago != "credito":
            return CERO
        pagado = sum((p.valor for p in self.pagos if p.fecha <= al), CERO)
        notas = sum((n.total for n in self.notas_credito if n.fecha <= al and n.forma_pago == "credito"), CERO)
        return self.total - pagado - notas

    def forma_pago_nota_credito(self, ref, pedida):
        """Forma de pago que le corresponde a esta NC de proveedor frente a su factura `ref`: a crédito si cabe en lo
        que la factura a crédito tiene por pagar (rebaja 2205); de contado si la factura es de contado o ya está
        pagada en esa parte (reintegro al banco). ValueError si supera la factura o si se pidió a crédito una NC
        que no cabe en lo pendiente."""
        otras = [n for n in ref.notas_credito if n is not self and (self.id is None or n.id != self.id)]
        if self.total > ref.total - sum((n.total for n in otras), CERO):
            raise ValueError("La nota crédito supera el valor pendiente de la factura del proveedor.")
        if ref.forma_pago == "credito":
            pendiente = (ref.total - sum((p.valor for p in ref.pagos), CERO)
                         - sum((n.total for n in otras if n.forma_pago == "credito"), CERO))
            if self.total <= pendiente:
                return "credito"
            if pedida == "credito":
                raise ValueError("La factura ya está pagada en esa parte: registre la nota crédito de contado con el banco "
                                 "donde el proveedor reintegró el dinero (o divídala: lo pendiente a crédito y el resto de "
                                 "contado).")
        elif pedida == "credito":
            raise ValueError("La factura del proveedor es de contado: registre la nota crédito de contado con el banco "
                             "donde el proveedor reintegró el dinero.")
        return "contado"


class PagoGasto(Base):
    __tablename__ = "pagos_gasto"
    id: Mapped[int] = mapped_column(primary_key=True)
    gasto_id: Mapped[int] = mapped_column(ForeignKey("gastos.id", ondelete="CASCADE"))
    fecha: Mapped[date] = mapped_column(Date)
    cuenta_pago: Mapped[str] = mapped_column(ForeignKey("cuentas.codigo"))
    valor: Mapped[Decimal] = mapped_column(Dinero)

    gasto: Mapped[Gasto] = relationship(back_populates="pagos")


class PagoImpuesto(Base):
    """Pago de recibo 2593 (anticipo SIMPLE + IVA bimestral) u otra declaración."""
    __tablename__ = "pagos_impuesto"
    id: Mapped[int] = mapped_column(primary_key=True)
    formulario: Mapped[str] = mapped_column(String(6), default="2593")  # 2593 | 260 | 300
    anio: Mapped[int] = mapped_column(Integer)
    bimestre: Mapped[int | None] = mapped_column(Integer)
    fecha: Mapped[date] = mapped_column(Date)
    valor_simple: Mapped[Decimal] = mapped_column(Dinero, default=CERO)
    valor_iva: Mapped[Decimal] = mapped_column(Dinero, default=CERO)
    banco_id: Mapped[int] = mapped_column(ForeignKey("bancos.id"))
    numero_formulario: Mapped[str | None] = mapped_column(String(40))
    archivo: Mapped[str | None] = mapped_column(String(250))
    # Datos leídos del Formulario 2593 adjunto (informativos)
    ingresos_declarados: Mapped[Decimal | None] = mapped_column(Dinero)   # casilla 39
    componente_ica: Mapped[Decimal | None] = mapped_column(Dinero)        # casilla 76, incluido en valor_simple
    aportes_pension: Mapped[Decimal | None] = mapped_column(Dinero)       # descuento por aportes a pensión
    recibo_490: Mapped[str | None] = mapped_column(String(20))            # casilla 80

    banco: Mapped[Banco] = relationship()

    @property
    def total(self):
        return self.valor_simple + self.valor_iva


class MovimientoBanco(Base):
    """Línea de un extracto bancario importado, para conciliación."""
    __tablename__ = "movimientos_banco"
    __table_args__ = (UniqueConstraint("banco_id", "huella"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    banco_id: Mapped[int] = mapped_column(ForeignKey("bancos.id"))
    fecha: Mapped[date] = mapped_column(Date, index=True)
    descripcion: Mapped[str] = mapped_column(String(250))
    valor: Mapped[Decimal] = mapped_column(Dinero)  # positivo entra, negativo sale
    referencia: Mapped[str | None] = mapped_column(String(80))
    huella: Mapped[str] = mapped_column(String(64))  # evita importar dos veces la misma línea
    estado: Mapped[str] = mapped_column(String(12), default="pendiente")  # pendiente | conciliado | ignorado
    origen_tipo: Mapped[str | None] = mapped_column(String(12))  # recaudo | pagogasto | gasto | impuesto | asiento
    origen_id: Mapped[int | None] = mapped_column(Integer)
    creado_aqui: Mapped[bool] = mapped_column(Boolean, default=False)  # el documento vinculado lo creó la conciliación
    # Cuenta con que estaba pagado el gasto antes de pasarlo a este banco al conciliar: «Deshacer» la devuelve
    cuenta_anterior: Mapped[str | None] = mapped_column(String(12))
    importado: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    banco: Mapped[Banco] = relationship()


class CorreoProcesado(Base):
    __tablename__ = "correos_procesados"
    id: Mapped[int] = mapped_column(primary_key=True)
    mensaje_id: Mapped[str] = mapped_column(String(250), unique=True)
    fecha: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    asunto: Mapped[str | None] = mapped_column(String(250))
    resultado: Mapped[str | None] = mapped_column(Text)


class DocumentoPendiente(Base):
    """Documento recibido (Adjuntar, correo o carpeta vigilada) que no se pudo registrar solo: queda en la bandeja con
    el motivo hasta que el usuario lo resuelva o lo descarte. El archivo se conserva siempre."""
    __tablename__ = "documentos_pendientes"
    __table_args__ = (UniqueConstraint("huella", "clave"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    tipo: Mapped[str] = mapped_column(String(15))  # xml | pila | 2593 | certificacion | extracto | correo | otro
    nombre: Mapped[str] = mapped_column(String(250))
    archivo: Mapped[str | None] = mapped_column(String(250))  # vacío solo en los avisos del correo
    clave: Mapped[str] = mapped_column(String(120), default="")  # CUFE, número de planilla o de formulario
    huella: Mapped[str] = mapped_column(String(64))  # sha1 del contenido
    motivo: Mapped[str] = mapped_column(String(20))  # posible_duplicado | bloqueado | ajeno | error | por_confirmar | elegir_banco | por_leer | leido
    mensaje: Mapped[str | None] = mapped_column(Text)
    gasto_id: Mapped[int | None] = mapped_column(ForeignKey("gastos.id", ondelete="SET NULL"))  # gasto que parece ser el mismo
    origen: Mapped[str] = mapped_column(String(10), default="manual")  # manual | correo | carpeta
    estado: Mapped[str] = mapped_column(String(12), default="pendiente", index=True)  # pendiente | resuelto | descartado
    creado: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    ya_registrados: Mapped[str | None] = mapped_column(Text)  # del correo por volver a leer: lo que sí se registró antes
    lectura: Mapped[str | None] = mapped_column(Text)  # JSON: lo que leyó Claude en el soporte de un gasto


class Bitacora(Base):
    """Historial de cambios: qué se creó, modificó o eliminó y cuándo."""
    __tablename__ = "bitacora"
    id: Mapped[int] = mapped_column(primary_key=True)
    fecha: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, index=True)
    accion: Mapped[str] = mapped_column(String(10))  # crear | editar | borrar
    entidad: Mapped[str] = mapped_column(String(30))
    entidad_id: Mapped[int | None] = mapped_column(Integer)
    descripcion: Mapped[str] = mapped_column(String(300))
    detalle: Mapped[str | None] = mapped_column(Text)


class Vencimiento(Base):
    __tablename__ = "vencimientos"
    id: Mapped[int] = mapped_column(primary_key=True)
    obligacion: Mapped[str] = mapped_column(String(120))
    periodo: Mapped[str | None] = mapped_column(String(60))
    fecha: Mapped[date] = mapped_column(Date)
    cumplido: Mapped[bool] = mapped_column(Boolean, default=False)
    notas: Mapped[str | None] = mapped_column(Text)
    # calculada: la puso app/calendario.py con el NIT; oficial: confirmada; usuario: la cambió el usuario
    estado: Mapped[str] = mapped_column(String(12), default="oficial")
    norma: Mapped[str | None] = mapped_column(String(120))
