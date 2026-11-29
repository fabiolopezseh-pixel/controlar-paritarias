import os
import json
import time
import datetime
import xml.etree.ElementTree as ET
import requests
from bs4 import BeautifulSoup
from google import genai
from google.genai import types

ARCHIVO_JSON = "paritarias_ar.json"

# Fuentes RSS públicas de portales laborales argentinos especializados en escalas CCT
FEEDS_PARITARIAS = [
    "https://www.ignacioonline.com.ar/feed/",
    "https://sueldosyjornales.com.ar/feed/",
    "https://mundogremial.com/feed/",
]

PALABRAS_CLAVE_CCT = [
    "paritaria", "paritarias", "escala", "escalas", "salarial",
    "sanidad", "fatsa", "120/75", "42/89", "122/75", "108/75",
    "comercio", "faecys", "130/75", "call center", "781/20",
    "seguridad", "507/07", "upsra",
    "uocra", "76/75", "construccion",
    "uom", "260/75", "metalurgic",
    "camioneros", "40/89"
]

HEADERS_HTTP = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
}


def cargar_actual():
    with open(ARCHIVO_JSON, "r", encoding="utf-8") as f:
        return json.load(f)


def guardar_actualizado(data):
    with open(ARCHIVO_JSON, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def limpiar_html(html_crudo: str) -> str:
    soup = BeautifulSoup(html_crudo, "html.parser")
    for tag in soup(["script", "style", "nav", "footer", "aside"]):
        tag.decompose()
    texto = soup.get_text(separator=" ", strip=True)
    return " ".join(texto.split())


def recolectar_novedades_web() -> str:
    """Descarga los últimos artículos de escalas salariales desde feeds RSS públicos."""
    articulos_relevantes = []
    urls_vistas = set()

    for feed_url in FEEDS_PARITARIAS:
        try:
            print(f"Consultando feed: {feed_url}")
            resp = requests.get(feed_url, headers=HEADERS_HTTP, timeout=15)
            if resp.status_code != 200:
                print(f"No se pudo leer {feed_url} (HTTP {resp.status_code})")
                continue

            root = ET.fromstring(resp.content)
            items = root.findall(".//item")[:20]

            for item in items:
                titulo = (item.findtext("title") or "").strip()
                link = (item.findtext("link") or "").strip()
                pub_date = (item.findtext("pubDate") or "").strip()
                descripcion = item.findtext("description") or ""
                contenido_encoded = ""
                for child in item:
                    if child.tag.endswith("encoded") and child.text:
                        contenido_encoded = child.text
                        break

                texto_combinado = f"{titulo} {limpiar_html(descripcion)}".lower()
                if not any(kw in texto_combinado for kw in PALABRAS_CLAVE_CCT):
                    continue
                if link in urls_vistas:
                    continue
                urls_vistas.add(link)

                cuerpo_texto = limpiar_html(contenido_encoded) if contenido_encoded else limpiar_html(descripcion)

                # Si el feed solo trae un resumen corto, descargar el artículo completo
                if len(cuerpo_texto) < 600 and link:
                    try:
                        art_resp = requests.get(link, headers=HEADERS_HTTP, timeout=15)
                        if art_resp.status_code == 200:
                            soup_art = BeautifulSoup(art_resp.text, "html.parser")
                            contenedor = soup_art.find("article") or soup_art.find("main") or soup_art.body
                            if contenedor:
                                cuerpo_texto = limpiar_html(str(contenedor))
                    except Exception:
                        pass

                articulos_relevantes.append(
                    f"--- FUENTE: {titulo} ({pub_date}) ---\n{cuerpo_texto[:3500]}"
                )

                if len(articulos_relevantes) >= 12:
                    break

        except Exception as e:
            print(f"Error procesando {feed_url}: {e}")

    print(f"Total de artículos paritarios recolectados: {len(articulos_relevantes)}")
    return "\n\n".join(articulos_relevantes)


def obtener_candidatos(client):
    disponibles = []
    for m in client.models.list():
        nombre = m.name.replace("models/", "")
        if ("flash" in nombre or "gemma" in nombre) and "image" not in nombre and "audio" not in nombre and "tts" not in nombre:
            disponibles.append(nombre)

    prioridad = [
        "gemini-2.5-flash-lite",
        "gemini-2.0-flash-lite",
        "gemini-2.0-flash",
        "gemini-1.5-flash",
        "gemini-3.8-flash",
    ]
    ordenados = [m for m in prioridad if m in disponibles]
    for m in disponibles:
        if m not in ordenados:
            ordenados.append(m)
    return ordenados


def generar_con_free_tier(client, modelos, prompt):
    for modelo in modelos:
        try:
            print(f"Analizando textos con {modelo} (Free Tier)...")
            resp = client.models.generate_content(
                model=modelo,
                contents=prompt,
                config=types.GenerateContentConfig(
                    temperature=0.1,
                ),
            )
            if resp and resp.text:
                return resp.text
        except Exception as e:
            print(f"Aviso en {modelo}: {e}")
            time.sleep(2)

    raise RuntimeError("Ningún modelo gratuito respondió con cuota disponible.")


def main():
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise ValueError("Falta la variable de entorno GEMINI_API_KEY")

    data_actual = cargar_actual()
    hoy = datetime.datetime.now()
    mes_anio_actual = hoy.strftime("%Y-%m")

    contexto_web = recolectar_novedades_web()
    if not contexto_web.strip():
        print("No se obtuvieron artículos nuevos de los feeds en esta ejecución. Se conserva el JSON actual.")
        return

    client = genai.Client(api_key=api_key)
    modelos = obtener_candidatos(client)

    prompt = f"""
Eres un especialista en liquidación de sueldos y Convenios Colectivos de Trabajo (CCT) de Argentina.
Fecha actual de ejecución: {hoy.strftime("%Y-%m-%d")} ({mes_anio_actual}).

A continuación tienes dos bloques:
1) El JSON actual de escalas salariales de la app ControlAR.
2) Extractos recién descargados de portales laborales argentinos con las últimas paritarias publicadas.

=== JSON ACTUAL ===
{json.dumps(data_actual, ensure_ascii=False, indent=2)}

=== NOTICIAS Y ESCALAS RECIENTES EXTRAÍDAS DE INTERNET ===
{contexto_web}

REGLAS ESTRICTAS:
1. Mantén EXACTAMENTE la misma estructura de claves JSON, nombres de rubros, nombres de convenios, iconos y nombres de categorías del JSON original ("version", "actividades", "icon", "convenios", "categorias", etc.). No agregues, traduzcas ni elimines claves.
2. Analiza los extractos de internet: si encuentras una tabla salarial o acuerdo paritario oficial vigente para {mes_anio_actual} o posterior que corresponda claramente a alguno de los convenios y categorías del JSON, actualiza el monto básico (como string numérico sin puntos ni signos, ej: "1950000") SOLO si supera el valor actual.
3. Si un convenio no aparece en las noticias extraídas o los montos no son claros, conserva EXACTAMENTE el valor numérico que ya tenía el JSON original. Nunca inventes ni estimes montos.
4. Si al menos un salario básico cambió respecto al JSON original, actualiza el campo "version" al formato "{hoy.strftime("%Y.%m")}.{hoy.strftime("%d")}". Si no hubo cambios, conserva exactamente la misma "version".
5. Devuelve ÚNICAMENTE el objeto JSON válido, sin bloques markdown (```json) ni explicaciones adicionales.
"""

    texto_crudo = generar_con_free_tier(client, modelos, prompt)
    texto_limpio = texto_crudo.strip()
    if texto_limpio.startswith("```"):
        lineas = texto_limpio.splitlines()
        lineas = [l for l in lineas if not l.strip().startswith("```")]
        texto_limpio = "\n".join(lineas).strip()

    try:
        nueva_data = json.loads(texto_limpio)
    except json.JSONDecodeError as e:
        print("Error al parsear respuesta JSON:", texto_limpio)
        raise e

    if "actividades" not in nueva_data or len(nueva_data["actividades"]) != len(data_actual["actividades"]):
        raise ValueError("La respuesta alteró la estructura de actividades. Se aborta el guardado.")

    if json.dumps(nueva_data["actividades"], sort_keys=True) == json.dumps(data_actual["actividades"], sort_keys=True):
        print("Escalas verificadas contra las noticias recientes: no hubo aumentos nuevos para los convenios cargados.")
        return

    guardar_actualizado(nueva_data)
    print(f"¡Paritarias actualizadas automáticamente! Nueva versión: {nueva_data.get('version')}")


if __name__ == "__main__":
    main()
