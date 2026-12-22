# Quepacha

Libera espacio de WhatsApp y mantén copias fuera de tu teléfono. Visor local de chats exportados: se ve como
WhatsApp, funciona en tu navegador, sin dependencias (solo Python 3) y sin conexión (salvo la vista previa
de enlaces, si la pides).

> **English:** Quepacha is an offline viewer for exported WhatsApp chats. Export a chat from WhatsApp, drop the
> `.zip` in this folder and run `python3 app/server.py`, then open http://127.0.0.1:8377/. The interface is in
> Spanish. It has **no login**: never expose it to the internet without an access control in front.

No está afiliado a WhatsApp ni a Meta. Es un complemento: no sustituye su cifrado ni su copia de seguridad.

## Uso

Requisitos: Python 3.9 o superior y, opcionalmente, `ffmpeg`. Probado en macOS y Linux; en Windows no se ha
probado (el comando sería `py app\server.py`).

```bash
git clone https://github.com/lalbertoeu/quepacha.git
cd quepacha
python3 app/server.py
```

1. Exporta cada chat desde WhatsApp (en el chat: nombre del contacto o ⋮ › Más › **Exportar chat**).
2. Deja los `.zip` en la carpeta de Quepacha.
3. `python3 app/server.py` (en macOS, doble clic en `Quepacha.command`) y abre http://127.0.0.1:8377/

Con la página abierta, los zip nuevos aparecen solos en unos segundos.

## Multimedia

La pestaña **Multimedia** reúne los archivos de todos los chats. Se filtra por tipo (fotos, vídeos, GIF, audios, PDF,
otros documentos, stickers, contactos), por chat, por enviados o recibidos y por texto, y se ordena por fecha o tamaño.
La etiqueta de color indica el chat o grupo de origen (👥); al pulsarla se abre el mensaje. El zip de origen aparece al
pasar el ratón por la etiqueta o al abrir el archivo. Las miniaturas de vídeo necesitan `ffmpeg`.

La casilla **Agrupar iguales** muestra una sola vez los archivos idénticos (mismo contenido) enviados en varios chats, con las
etiquetas de todos los chats donde estaban, como en Enlaces. Sin marcar, se ve cada envío por separado. Se recuerda la
elección, y con ella activa se puede ordenar por «más compartidos».

Las miniaturas se crean una vez, de hasta 420 px (JPEG de calidad alta; WebP o PNG si la imagen puede tener transparencia,
como stickers y bitmojis) y se guardan en `.cache/thumbs/` hasta 3 GB. Sobreviven a los reinicios, así que el visor no
vuelve a leer los originales de los zip para enseñar la cuadrícula. Si `ffmpeg` no puede crear una, se usa el original.

La sección **Enlaces** reúne las direcciones enviadas en los chats. Cada una sale una sola vez, con quién la envió,
en qué chats y cuándo; se puede ordenar por «más compartidos». Se ignoran diferencias como `www.`, la barra final,
los parámetros de seguimiento o `youtu.be` frente a `youtube.com`.

El botón **Vista previa** es lo único del visor que sale a internet, y solo cuando lo pulsas: el servidor visita esa
web (que verá su IP) para leer el título, la descripción, la imagen y datos como el autor o la fecha. No accede a
direcciones de la red local y guarda el resultado en `.cache/previews/`. YouTube no siempre da la descripción y la
duración de un vídeo; en ese caso salen el título, el canal y la miniatura.

El punto rojo sobre el icono indica que el chat es un grupo.

## Varias exportaciones del mismo chat

`Chat.zip` (original), `Chat1.zip`, `Chat2.zip`… se muestran como un solo hilo. También valen `Chat 1`,
`Chat-1`, `Chat_1` y `Chat (1)`. Si el contacto se llama de verdad «Eva 2», no se confunde con «Eva».

- Los mensajes repetidos entre zips se unen; los que falten en alguno se conservan.
- Si un mensaje se editó después, se ve el texto nuevo marcado «Editado».
- Si se borró después, se conserva el contenido antiguo con un aviso.
- Si vacías la multimedia del móvil y vuelves a exportar, cada foto, vídeo o documento sale una sola vez, con el
  archivo del zip antiguo. **Conserva los zip anteriores**: son la única copia de lo que borres del móvil.
- Si un miembro de un grupo cambia de nombre entre exportaciones, sus mensajes no se duplican.
- `Chat copia.zip` es **otro hilo** de la misma persona (teléfono antiguo o segundo teléfono) y no se mezcla con
  `Chat.zip`. Sus actualizaciones son `Chat copia1.zip`, `Chat copia2.zip`…

## Agenda y fotos de perfil

`contacts/` guarda la agenda (`agenda.json`) y las fotos. Los chats se asocian por nombre, también los que exportes más
adelante. `python3 app/contacts.py whatsapp-contacts.json` importa una extracción de WhatsApp Web: añade y actualiza,
y si alguien quita su foto conserva la última conocida. `python3 app/contacts.py contactos.vcf` importa las vCard de la app
Contactos (en ella: Archivo › Exportar › Exportar vCard) y sustituye a las anteriores; las notas no se guardan.

## Notas

- El visor no muestra reacciones, respuestas citadas ni confirmaciones de lectura.
  Los ✓✓ son decorativos.
- Si tus mensajes salen en el lado equivocado, elige quién eres en el icono de persona (se guarda en `config.json`).
- Los zip de más de 4 GB del iPhone traen el índice incompleto; el visor recupera lo que falta sin modificarlos.
  `Convertir zips grandes.command` los reescribe como Zip64 válidos (los abre cualquier programa) tras verificarlos, y
  guarda el original en `originales/`, que el visor no lee.
- `.cache/media/` contiene archivos extraídos de los zip; se vacía al arrancar y se limita a 2 GB. `.cache/thumbs/` guarda
  las miniaturas y no se vacía.
- `.gitignore` excluye zips, caché y configuración: son conversaciones privadas.
- Los audios `.opus` se convierten con `ffmpeg` (si está instalado) solo cuando el navegador no los admite.

## Docker

```bash
cd docker && cp .env.example .env   # pon la IP o el nombre con el que lo abrirás
mkdir -p data                       # los zip van aquí (docker/data/)
docker compose up -d --build
```

## Acceso desde fuera de casa

**Quepacha no tiene usuario ni contraseña.** Usa una red privada (Tailscale o similar) o un túnel con control de
acceso delante (por ejemplo Cloudflare Tunnel con Cloudflare Access). El zip exportado no va cifrado.

Tests: `python3 -m unittest discover -s tests`

Licencia MIT.
