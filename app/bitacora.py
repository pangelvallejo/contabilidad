"""Historial automático de cambios (antes de cada flush de la sesión)."""
from datetime import date
from decimal import Decimal

from sqlalchemy import event, inspect
from sqlalchemy.orm import object_session

from .formato import pesos
from .models import (Asiento, Banco, Bitacora, CategoriaGasto, CertificacionParticipacion, Config, ContratoParticipacion,
                     CruceAnticipo, DocumentoVenta, Gasto, MovimientoBanco, OtroIngreso, PagoGasto, PagoImpuesto, PagoParticipacion,
                     DescuentoNomina, DocumentoPendiente, Empleado, LineaNomina, NominaEmpleado, PagoPrestacion, PlanillaPila,
                     Recaudo, Tercero, Vencimiento)


def _nombre_de(o, relacion, modelo):
    """Nombre del registro relacionado. En un registro nuevo puede estar solo el objeto o solo el número (`x_id`)."""
    otro = getattr(o, relacion)
    if otro is None and (numero := getattr(o, relacion + "_id")) is not None:
        otro = object_session(o).get(modelo, numero)
    return otro


def _empleado(o):
    """Nombre de la persona de un Empleado, de una nómina o de un pago de prestaciones."""
    if isinstance(o, (NominaEmpleado, PagoPrestacion)):
        o = _nombre_de(o, "empleado", Empleado)
    t = _nombre_de(o, "tercero", Tercero) if o is not None else None
    return t.nombre if t is not None else "empleado"


def _linea_nomina(o):
    n = _nombre_de(o, "nomina", NominaEmpleado)
    return f"{o.nombre} {pesos(o.valor)}" + (f" · {n.periodo} {_empleado(n)}" if n is not None else "")


VIGILADOS = {
    DocumentoVenta: ("Factura de venta", lambda o: f"{o.tipo} {o.numero}"),
    Recaudo: ("Recaudo", lambda o: f"{o.fecha} {o.valor}"),
    CruceAnticipo: ("Cruce de anticipo", lambda o: f"{o.fecha} {o.valor}"),
    PlanillaPila: ("Planilla de seguridad social (PILA)", lambda o: f"{o.numero} · mes trabajado {o.periodo_pension} · {pesos(o.total)}"),
    Empleado: ("Empleado", lambda o: f"{_empleado(o)} · salario {pesos(o.salario or 0)}"),
    NominaEmpleado: ("Nómina", lambda o: f"{o.periodo} {_empleado(o)} · salario {pesos(o.salario or 0)}"),
    LineaNomina: ("Pago adicional de nómina", _linea_nomina),
    DescuentoNomina: ("Descuento de nómina", _linea_nomina),
    PagoPrestacion: ("Pago de prestaciones", lambda o: f"{o.nombre} {_empleado(o)} · {pesos(o.valor or 0)}"),
    Gasto: ("Gasto", lambda o: f"{o.numero or o.tipo_soporte} {o.fecha} {o.total}"),
    PagoGasto: ("Pago a proveedor", lambda o: f"{o.fecha} {o.valor}"),
    PagoImpuesto: ("Pago de impuesto", lambda o: f"{o.formulario} {o.anio} {o.fecha}"),
    Tercero: ("Tercero", lambda o: f"{o.nombre} ({o.nit})"),
    Banco: ("Banco", lambda o: o.nombre),
    CategoriaGasto: ("Categoría de gasto", lambda o: o.nombre),
    Config: ("Configuración", lambda o: o.clave),
    Vencimiento: ("Vencimiento", lambda o: f"{o.obligacion} {o.periodo or ''}"),
    MovimientoBanco: ("Movimiento bancario", lambda o: f"{o.fecha} {o.valor} {o.descripcion[:40]}"),
    OtroIngreso: ("Ingreso sin factura", lambda o: f"{o.fecha} {o.concepto[:40]} {o.valor}"),
    ContratoParticipacion: ("Contrato de cuentas en participación", lambda o: o.nombre),
    CertificacionParticipacion: ("Certificación de cuentas en participación", lambda o: f"{o.fecha} {o.valor}"),
    PagoParticipacion: ("Pago de cuentas en participación", lambda o: f"{o.fecha} {o.valor}"),
    DocumentoPendiente: ("Documento por resolver", lambda o: o.nombre),
}
IGNORAR_CAMPOS = {"creado", "importado", "xml_archivo", "pdf_archivo", "soporte_archivo", "otros_soportes", "ya_registrados", "previo", "detalle_cuadra", "causacion",
                  "antes_de_completar", "motivo", "mensaje", "huella", "gasto_id", "lectura"}


# Campos que guardan el número interno de otro registro: en el historial sale su nombre
REFERENCIAS = {"banco_id": Banco, "pago_banco_id": Banco, "tercero_id": Tercero, "cliente_id": Tercero,
               "proveedor_id": Tercero, "gestor_id": Tercero, "categoria_id": CategoriaGasto, "planilla_id": PlanillaPila}
# Nombre con que se guarda el cambio de un campo cuyo nombre interno no se entiende al leerlo
ALIAS_CAMPOS = {"pago_banco_id": "banco_de_pago", "pago_fecha": "fecha_de_pago", "pago_valor": "valor_pagado",
                "planilla_id": "planilla_de_la_pila"}


def _valor(obj, campo, v):
    if v is not None and campo in REFERENCIAS and (sesion := object_session(obj)) is not None:
        otro = sesion.get(REFERENCIAS[campo], v)
        if otro is not None:
            return str(getattr(otro, "nombre", None) or getattr(otro, "numero", v)).replace("; ", ", ")[:80]
    return _texto(v)


def _texto(v):
    if isinstance(v, Decimal):
        from .formato import numero
        return numero(v)
    if isinstance(v, date):
        return v.isoformat()
    return "" if v is None else str(v)[:80]


SENSIBLES = ("clave", "token", "password", "contrasena")
# Marcas internas que cambian solas (respaldo automático, aviso de versión): no son acciones del usuario.
CONFIG_SILENCIOSA = {"ultimo_respaldo", "actualizacion_disponible", "gastos_distintos", "claude_uso"}


def _cambios(obj):
    if isinstance(obj, Config) and any(x in (obj.clave or "").lower() for x in SENSIBLES):
        return "valor: •••• → ••••"
    partes = []
    estado = inspect(obj)
    for attr in estado.attrs:
        if attr.key in IGNORAR_CAMPOS or attr.key in estado.mapper.relationships or not hasattr(attr, "history"):
            continue
        h = attr.history
        if h.has_changes() and not isinstance(attr.value, list):
            antes = h.deleted[0] if h.deleted else None
            despues = h.added[0] if h.added else None
            if _texto(antes) != _texto(despues):
                partes.append(f"{ALIAS_CAMPOS.get(attr.key, attr.key)}: {_valor(obj, attr.key, antes) or '—'} → "
                              f"{_valor(obj, attr.key, despues) or '—'}")
    # Asignar el registro relacionado (g.categoria = c) cambia el campo `_id` después de este punto: se anota aquí
    for rel in estado.mapper.relationships:
        if rel.uselist or len(rel.local_columns) != 1:
            continue
        campo = estado.mapper.get_property_by_column(next(iter(rel.local_columns))).key
        h = estado.attrs[rel.key].history
        if campo == "id" or campo in IGNORAR_CAMPOS or not h.has_changes() or estado.attrs[campo].history.has_changes():
            continue
        numero, otro = getattr(obj, campo), h.added[0] if h.added else None
        if otro is not None and getattr(otro, "id", None) == numero:
            continue
        nombre = str(getattr(otro, "nombre", None) or getattr(otro, "numero", None) or "—").replace("; ", ", ")[:80]
        partes.append(f"{ALIAS_CAMPOS.get(campo, campo)}: {_valor(obj, campo, numero) or '—'} → {nombre}")
    return "; ".join(partes)


def _registrar(session, _flush_context, _instances):
    if session.info.get("sin_bitacora"):
        return
    nuevos = []
    for obj in list(session.new):
        if type(obj) in VIGILADOS and not isinstance(obj, Config):  # la configuración solo se registra al cambiar
            nombre, desc = VIGILADOS[type(obj)]
            nuevos.append(Bitacora(accion="crear", entidad=nombre, entidad_id=None, descripcion=desc(obj)[:300]))
            obj._bitacora_pendiente = nuevos[-1]
    for obj in list(session.dirty):
        if isinstance(obj, Config) and obj.clave in CONFIG_SILENCIOSA:
            continue
        if type(obj) in VIGILADOS and session.is_modified(obj):
            cambios = _cambios(obj)
            if cambios:
                nombre, desc = VIGILADOS[type(obj)]
                nuevos.append(Bitacora(accion="editar", entidad=nombre, entidad_id=getattr(obj, "id", None),
                                       descripcion=desc(obj)[:300], detalle=cambios[:2000]))
    for obj in list(session.deleted):
        if type(obj) in VIGILADOS:
            nombre, desc = VIGILADOS[type(obj)]
            nuevos.append(Bitacora(accion="borrar", entidad=nombre, entidad_id=getattr(obj, "id", None),
                                   descripcion=desc(obj)[:300]))
    # Los asientos manuales también se registran; los automáticos ya quedan por su documento.
    for obj in list(session.new) + list(session.deleted):
        if isinstance(obj, Asiento) and obj.origen is None:
            accion = "crear" if obj in session.new else "borrar"
            nuevos.append(Bitacora(accion=accion, entidad="Asiento manual", entidad_id=getattr(obj, "id", None),
                                   descripcion=f"{obj.fecha} {obj.descripcion}"[:300]))
    for b in nuevos:
        session.add(b)


def _completar_ids(session, _ctx):
    for obj in session.identity_map.values():
        b = getattr(obj, "_bitacora_pendiente", None)
        if b is not None and b.entidad_id is None:
            b.entidad_id = getattr(obj, "id", None)
            del obj._bitacora_pendiente


def activar(session_factory):
    if not event.contains(session_factory, "before_flush", _registrar):
        event.listen(session_factory, "before_flush", _registrar)
        event.listen(session_factory, "after_flush_postexec", _completar_ids)
