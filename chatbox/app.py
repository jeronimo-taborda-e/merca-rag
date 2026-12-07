"""Chat web de MercaRAG con búsqueda textual y multimodal."""
from __future__ import annotations

import tempfile
import time
from pathlib import Path

import streamlit as st

from mercarag import busqueda, config, db, rag
from mercarag.embeddings import Modelos


st.set_page_config(page_title="MercaRAG | Chat", page_icon="🛒", layout="centered")

MODOS = {
    "Texto → texto": "texto_texto",
    "Texto → imagen": "texto_imagen",
    "Imagen → imagen": "imagen_imagen",
    "Imagen → texto": "imagen_texto",
}


@st.cache_resource(show_spinner="Cargando modelos de búsqueda…")
def cargar_modelos() -> Modelos:
    return Modelos()


def obtener_conexion():
    return db.get_connection()


def renderizar_fuentes_texto(fuentes: list[dict]) -> None:
    if fuentes:
        with st.expander(f"Fragmentos recuperados ({len(fuentes)})"):
            for fuente in fuentes:
                st.markdown(
                    f"**{fuente['codigo_doc']} — {fuente['titulo']}** "
                    f"(similitud {fuente['score']:.3f})"
                )
                st.caption(fuente["contenido"])


def renderizar_imagenes(resultados) -> None:
    if resultados.empty:
        st.info("No encontré imágenes en el catálogo. Revisa que estén cargadas en la base.")
        return
    for fila in resultados.itertuples():
        columnas = st.columns([1, 2])
        ruta = config.DATA_DIR / fila.ruta_archivo
        if ruta.is_file():
            columnas[0].image(str(ruta), use_container_width=True)
        else:
            columnas[0].caption("No se encontró el archivo de esta imagen.")
        producto = getattr(fila, "producto", None) or getattr(fila, "titulo", "")
        columnas[1].markdown(f"**{producto or fila.codigo_doc}**")
        columnas[1].caption(
            f"{fila.codigo_doc} · similitud {float(fila.score):.3f} · {fila.ruta_archivo}"
        )
        descripcion = getattr(fila, "descripcion", None)
        if descripcion:
            columnas[1].write(descripcion)


st.title("🛒 MercaRAG")
st.write("Busca en documentos y fotos del catálogo del supermercado.")

with st.sidebar:
    st.header("Tipo de búsqueda")
    modo = st.selectbox("Ruta", list(MODOS))
    cantidad = st.slider("Resultados", min_value=1, max_value=8, value=4)
    estrategia = st.selectbox(
        "Estrategia de fragmentación",
        options=list(config.ESTRATEGIAS),
        index=list(config.ESTRATEGIAS).index("semantico"),
        disabled=MODOS[modo] not in {"texto_texto", "imagen_texto"},
    )
    if MODOS[modo] == "texto_texto":
        st.caption(f"Modelo de respuesta: {config.LLM_MODEL}")
        if not config.GROQ_API_KEY:
            st.info("La búsqueda funciona. Para redactar respuestas necesitas configurar GROQ_API_KEY en .env.")

if modo == "Texto → texto":
    if "mensajes" not in st.session_state:
        st.session_state.mensajes = []
    for mensaje in st.session_state.mensajes:
        with st.chat_message(mensaje["role"]):
            st.markdown(mensaje["content"])
            if mensaje.get("latencia") is not None:
                st.caption(f"Búsqueda: {mensaje['latencia']:.0f} ms")
            renderizar_fuentes_texto(mensaje.get("fuentes", []))

    pregunta = st.chat_input("Escribe tu pregunta")
    if pregunta:
        st.session_state.mensajes.append({"role": "user", "content": pregunta})
        with st.chat_message("user"):
            st.markdown(pregunta)
        with st.chat_message("assistant"):
            conexion = None
            with st.spinner("Buscando en los documentos…"):
                try:
                    modelos = cargar_modelos()
                    conexion = obtener_conexion()
                    salida = rag.preguntar(
                        conexion, modelos, pregunta, estrategia=estrategia,
                        k=cantidad, k_imagenes=0,
                    )
                    fuentes = [
                        {
                            "codigo_doc": fila.codigo_doc,
                            "titulo": fila.titulo,
                            "score": float(fila.score),
                            "contenido": fila.contenido_chunk,
                        }
                        for fila in salida["resultados_texto"].itertuples()
                    ]
                    respuesta = salida["respuesta"] or (
                        "Encontré información relacionada, pero falta GROQ_API_KEY para redactar la respuesta."
                        if fuentes else "No encontré información relacionada en los documentos cargados."
                    )
                    mensaje = {
                        "role": "assistant", "content": respuesta, "fuentes": fuentes,
                        "latencia": salida["tiempo_recuperacion_ms"],
                    }
                    st.session_state.mensajes.append(mensaje)
                    st.markdown(respuesta)
                    st.caption(f"Búsqueda: {salida['tiempo_recuperacion_ms']:.0f} ms")
                    renderizar_fuentes_texto(fuentes)
                except Exception as error:
                    st.error(f"No pude completar la consulta: {error}")
                finally:
                    if conexion is not None and not conexion.closed:
                        conexion.close()

elif modo == "Texto → imagen":
    with st.form("buscar_texto_imagen"):
        texto = st.text_input("Describe la imagen o el producto que buscas")
        buscar = st.form_submit_button("Buscar imágenes")
    if buscar and texto.strip():
        conexion = None
        try:
            modelos = cargar_modelos()
            conexion = obtener_conexion()
            inicio = time.perf_counter()
            resultados = busqueda.buscar_texto_imagen(conexion, modelos, texto.strip(), k=cantidad)
            st.caption(f"Búsqueda: {(time.perf_counter() - inicio) * 1000:.0f} ms")
            renderizar_imagenes(resultados)
        except Exception as error:
            st.error(f"No pude buscar imágenes: {error}")
        finally:
            if conexion is not None and not conexion.closed:
                conexion.close()

else:
    with st.form("buscar_con_imagen"):
        archivo = st.file_uploader("Sube una imagen", type=["jpg", "jpeg", "png", "webp"])
        buscar = st.form_submit_button("Buscar")
    if buscar:
        if archivo is None:
            st.warning("Primero selecciona una imagen.")
        else:
            conexion = None
            try:
                modelos = cargar_modelos()
                conexion = obtener_conexion()
                extension = Path(archivo.name).suffix or ".jpg"
                with tempfile.TemporaryDirectory() as temporal:
                    ruta = Path(temporal) / f"consulta{extension}"
                    ruta.write_bytes(archivo.getvalue())
                    inicio = time.perf_counter()
                    if modo == "Imagen → imagen":
                        resultados = busqueda.buscar_imagen_imagen(conexion, modelos, ruta, k=cantidad)
                    else:
                        resultados = busqueda.buscar_imagen_texto(
                            conexion, modelos, ruta, k=cantidad, estrategia=estrategia
                        )
                st.image(archivo.getvalue(), caption="Imagen de consulta", width=220)
                st.caption(f"Búsqueda: {(time.perf_counter() - inicio) * 1000:.0f} ms")
                if modo == "Imagen → imagen":
                    renderizar_imagenes(resultados)
                elif resultados.empty:
                    st.info("No encontré fragmentos de texto relacionados con esta imagen.")
                else:
                    for fila in resultados.itertuples():
                        with st.expander(
                            f"{fila.codigo_doc} — {fila.titulo} · similitud {float(fila.score):.3f}",
                            expanded=True,
                        ):
                            st.write(fila.contenido_chunk)
            except Exception as error:
                st.error(f"No pude buscar con esa imagen: {error}")
            finally:
                if conexion is not None and not conexion.closed:
                    conexion.close()
