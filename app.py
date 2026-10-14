import streamlit as st
import qrcode
import os
import cv2
import numpy as np
from datetime import datetime
import uuid
from PIL import Image
import pandas as pd
import numpy as np
from io import BytesIO
import requests
import unicodedata
from urllib.parse import quote
from supabase import create_client, Client

# Tentar importar pyzbar, mas torná-lo opcional
try:
    from pyzbar.pyzbar import decode as pyzbar_decode
    PYZBAR_AVAILABLE = True
except (ImportError, FileNotFoundError):
    PYZBAR_AVAILABLE = False
    st.warning("⚠️ pyzbar não disponível. Usando apenas OpenCV para leitura de QR codes.")


# Configurações do Supabase

supabase_url = st.secrets.supabase.supabase_url
supabase_key = st.secrets.supabase.supabase_key
bucket_name = st.secrets.supabase.bucket_name

supabase: Client = create_client(supabase_url, supabase_key)

# Configuração de categorias
CATEGORIAS = {
    "nexthub": 100001,
    "nextonline": 150001,
    "nextevents": 200001,
    "federação": 250001,
    "nexttech": 300001,
    "nextmedia": 350001,
    "nexteducation": 400001
}

# Limite padrão de linhas por requisição do Supabase
PAGE_SIZE = 1000

st.set_page_config(page_title="Catálogo de Produtos", page_icon="📦")

# Funções do Banco de Dados
def insert_product(product_id, category, name, description, price, product_type, creation_date, image_url, qr_code_url):
    try:
        response = supabase.table('products').insert({
            "id": product_id,
            "category": category,
            "name": name,
            "description": description,
            "price": price,
            "type": product_type,
            "creation_date": creation_date,
            "image_url": image_url,
            "qr_code_url": qr_code_url
        }).execute()
        return response
    except Exception as e:
        st.error(f"Erro ao inserir produto: {str(e)}")
        return None

def get_product(product_id):
    try:
        response = supabase.table('products').select("*").eq("id", product_id).execute()
        return response.data[0] if response.data else None
    except Exception as e:
        st.error(f"Erro ao buscar produto: {str(e)}")
        return None

def get_all_products():
    # O Supabase devolve no máximo 1000 linhas por requisição, então buscamos em páginas
    # até não vir mais nada (sem isso os produtos mais antigos somem quando passar de 1000)
    try:
        products = []
        start = 0
        while True:
            response = supabase.table('products') \
                .select("*") \
                .order("creation_date", desc=True) \
                .order("id", desc=True) \
                .range(start, start + PAGE_SIZE - 1) \
                .execute()
            if not response.data:
                break
            products.extend(response.data)
            start += len(response.data)
        return products
    except Exception as e:
        st.error(f"Erro ao buscar produtos: {str(e)}")
        return []

def format_brl(value):
    # Formata no padrão brasileiro: R$ 1.234,56
    return f"R$ {float(value or 0):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")

def sum_prices(products):
    return sum(float(p.get('price') or 0) for p in products)

def slugify(text):
    # Remove acentos e espaços para usar no nome do arquivo (ex: "federação" -> "federacao")
    text = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode("ascii")
    return "_".join(text.lower().split())

def qr_code_download_url(product):
    # URL pública do QR Code com ?download= para o navegador baixar o arquivo direto do Storage
    url = product['qr_code_url'].rstrip('?')
    separator = '&' if '?' in url else '?'
    file_name = quote(f"qr_{product['name']}.png")
    return f"{url}{separator}download={file_name}"

def export_products_csv(products):
    # Exporta somente os produtos recebidos (já com os filtros de categoria/tipo aplicados)
    try:
        if not products:
            return None

        df = pd.DataFrame(products)
        columns = ["id", "category", "type", "name", "description", "price", "creation_date", "image_url", "qr_code_url"]
        available = [c for c in columns if c in df.columns]
        df = df[available].sort_values("id")
        if "price" in df.columns:
            df["price"] = pd.to_numeric(df["price"], errors="coerce")

        output = BytesIO()
        # decimal="," para o Excel em português somar os valores corretamente
        df.to_csv(output, index=False, encoding="utf-8-sig", sep=";", decimal=",")
        output.seek(0)
        return output.getvalue()
    except Exception as e:
        st.error(f"Erro ao exportar planilha: {str(e)}")
        return None

def update_product(product_id, name, product_type, description, price):
    try:
        response = supabase.table('products').update({
            "name": name,
            "type": product_type,
            "description": description,
            "price": price
        }).eq("id", product_id).execute()
        return response
    except Exception as e:
        st.error(f"Erro ao atualizar produto: {str(e)}")
        return None

# Funções de Upload
def upload_image(image_file, product_id):
    try:
        file_extension = image_file.name.split('.')[-1]
        file_path = f"{product_id}.{file_extension}"

        res = supabase.storage.from_(bucket_name).upload(
            path=file_path,
            file=image_file.getvalue(),
            file_options={"content-type": image_file.type}
        )
        return supabase.storage.from_(bucket_name).get_public_url(file_path)
    except Exception as e:
        st.error(f"Erro no upload da imagem: {str(e)}")
        return None

def upload_qr_code(qr_bytes, product_id):
    try:
        file_path = f"{product_id}_qrcode.png"
        res = supabase.storage.from_(bucket_name).upload(
            path=file_path,
            file=qr_bytes,
            file_options={"content-type": "image/png"}
        )
        return supabase.storage.from_(bucket_name).get_public_url(file_path)
    except Exception as e:
        st.error(f"Erro no upload do QR code: {str(e)}")
        return None

# Interface Principal
st.sidebar.title("Navegação")
page = st.sidebar.radio("Selecione a página:", ["Gerar QR Code", "Ler QR Code", "Ver Produtos Cadastrados"])

if page == "Gerar QR Code":
    st.title("📷 Gerador de QR Code para Produtos")

    if 'generated' not in st.session_state:
        st.session_state.generated = False
        st.session_state.qr_bytes = None
        st.session_state.product_name = ""
        st.session_state.image_url = ""

    with st.form("product_form"):
        category = st.selectbox(
            "Categoria do Produto*",
            options=list(CATEGORIAS.keys()),
            index=0
        )
        name = st.text_input("Nome do Produto*", max_chars=50)
        product_type = st.text_input("Tipo do Produto* (ex: cabo, monitor, teclado)", max_chars=30)
        description = st.text_area("Descrição do Produto", height=100)
        price = st.number_input(
            "Valor do Produto (R$)*",
            min_value=0.0,
            format="%.2f",
            step=0.01
        )
        image_file = st.file_uploader("Upload da Imagem do Produto*", type=['jpg', 'jpeg', 'png'])
        submitted = st.form_submit_button("Gerar QR Code")

        if submitted:
            if not name or not image_file or not category or price is None or not product_type:
                st.error("Preencha todos os campos obrigatórios (*)")
                st.session_state.generated = False
            else:
                try:
                    # Obter último ID da categoria
                    response = supabase.table('products') \
                        .select('id') \
                        .eq('category', category) \
                        .order('id', desc=True) \
                        .limit(1) \
                        .execute()

                    last_id = response.data[0]['id'] if response.data else None
                    next_id = last_id + 1 if last_id else CATEGORIAS[category]

                    product_id = next_id
                    image_url = upload_image(image_file, product_id)

                    if image_url:
                        qr = qrcode.make(str(product_id))
                        img_buffer = BytesIO()
                        qr.save(img_buffer, format="PNG")
                        qr_bytes = img_buffer.getvalue()
                        qr_code_url = upload_qr_code(qr_bytes, product_id)

                        if qr_code_url:
                            insert_product(
                                product_id=product_id,
                                category=category,
                                name=name,
                                description=description,
                                price=float(price),
                                product_type=product_type,
                                creation_date=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                                image_url=image_url,
                                qr_code_url=qr_code_url
                            )

                            st.session_state.qr_bytes = qr_bytes
                            st.session_state.product_name = name
                            st.session_state.generated = True
                            st.success("✅ Produto cadastrado com sucesso!")

                except Exception as e:
                    st.error(f"Erro ao gerar ID do produto: {str(e)}")

    if st.session_state.generated:
        st.download_button(
            label="Baixar QR Code",
            data=st.session_state.qr_bytes,
            file_name=f"qr_code_{st.session_state.product_name}.png",
            mime="image/png"
        )

elif page == "Ler QR Code":
    st.title("🔍 Leitor de QR Code")

    detected_data = None
    scan_method = st.radio("Escolha o método de leitura:", ["Usar Câmera", "Upload de Imagem"])

    def decode_qr(image):
        try:
            if image.dtype == bool:
                image = image.astype(np.uint8) * 255

            if len(image.shape) == 3:
                image = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)

            # Tentar pyzbar primeiro, se disponível
            if PYZBAR_AVAILABLE:
                decoded_objects = pyzbar_decode(image)
                if decoded_objects:
                    return decoded_objects[0].data.decode('utf-8')

            # Usar OpenCV como principal ou fallback
            detector = cv2.QRCodeDetector()
            data, _, _ = detector.detectAndDecode(image)
            return data if data else None

        except Exception as e:
            st.error(f"Erro no processamento: {str(e)}")
            return None

    if scan_method == "Usar Câmera":
        camera_image = st.camera_input("Aponte a câmera para o QR Code")
        if camera_image:
            try:
                image = np.array(Image.open(camera_image).convert('L'))
                detected_data = decode_qr(image)
            except Exception as e:
                st.error(f"Erro na leitura: {str(e)}")
                detected_data = None
    else:
        uploaded_file = st.file_uploader("Carregue uma imagem com QR Code", type=['jpg', 'jpeg', 'png'])
        if uploaded_file:
            try:
                image = np.array(Image.open(uploaded_file).convert('L'))
                detected_data = decode_qr(image)
            except Exception as e:
                st.error(f"Erro na leitura: {str(e)}")
                detected_data = None

    if detected_data:
        try:
            product_id = int(detected_data.strip())
            product = get_product(product_id)

            if product:
                st.success("✅ QR Code detectado com sucesso!")
                st.subheader("📋 Detalhes do Produto")

                col1, col2 = st.columns([1, 2])

                with col1:
                    st.image(
                        product['image_url'],
                        caption="Foto do Produto",
                        width='stretch'
                    )
                    qr_img = qrcode.make(str(product_id))
                    st.image(
                        np.array(qr_img.convert("RGB")),
                        caption="QR Code do Produto",
                        width='stretch'
                    )

                with col2:
                    st.markdown(f"""
                        **Categoria:**
                        {product['category'].upper()}

                        **Tipo:**
                        {(product.get('type') or 'Não especificado').upper()}

                        **Nome do Produto:**
                        {product['name']}

                        **Descrição:**
                        {product['description'] or 'Sem descrição'}

                        **Valor:**
                        R$ {product.get('price', 0):.2f}

                        **Data de Cadastro:**
                        {datetime.fromisoformat(product['creation_date'].replace('Z', '+00:00')).strftime('%d/%m/%Y %H:%M')}

                        **ID Único:**
                        `{product_id}`
                        """)
                    if st.button("📋 Copiar ID"):
                        st.session_state.clipboard = product_id
                        st.toast("ID copiado para a área de transferência!")

            else:
                st.error("⚠️ Produto não encontrado no banco de dados")
                st.markdown(f"Dados recebidos: `{detected_data}`")

        except Exception as e:
            st.error(f"Erro ao carregar dados: {str(e)}")
            st.write("Detalhes técnicos:", detected_data)

elif page == "Ver Produtos Cadastrados":
    st.title("📦 Produtos Cadastrados")

    # Buscar todos os produtos
    all_products = get_all_products()

    # Obter tipos únicos dos produtos
    product_types = ["Todos"] + sorted(list(set([p.get('type', 'Sem tipo') for p in all_products if p.get('type')])))

    # Filtros em colunas
    col_filter1, col_filter2 = st.columns(2)

    with col_filter1:
        selected_category = st.selectbox(
            "Filtrar por categoria:",
            options=["Todas"] + list(CATEGORIAS.keys())
        )

    with col_filter2:
        selected_type = st.selectbox(
            "Filtrar por tipo:",
            options=product_types
        )

    # Aplicar filtros
    products = all_products

    if selected_category != "Todas":
        products = [p for p in products if p['category'] == selected_category]

    if selected_type != "Todos":
        products = [p for p in products if p.get('type') == selected_type]

    if not products:
        st.info("Nenhum produto encontrado para os filtros selecionados.")
    else:
        total_items = len(products)
        total_value = sum_prices(products)

        col_metric1, col_metric2 = st.columns(2)
        col_metric1.metric("Quantidade de itens", total_items)
        col_metric2.metric("Valor total", format_brl(total_value))

        if selected_category == "Todas":
            # Resumo por vertical: quantidade e valor de cada uma
            categories = sorted({p['category'] for p in products}, key=lambda c: CATEGORIAS.get(c, float('inf')))
            summary = []
            for category in categories:
                category_products = [p for p in products if p['category'] == category]
                summary.append({
                    "Vertical": category,
                    "Itens": len(category_products),
                    "Valor total": format_brl(sum_prices(category_products))
                })
            st.dataframe(pd.DataFrame(summary), hide_index=True, width='stretch')

        # A planilha leva somente os produtos do filtro atual
        csv_data = export_products_csv(products)
        if csv_data:
            file_filter = [selected_category if selected_category != "Todas" else "todas"]
            if selected_type != "Todos":
                file_filter.append(selected_type)
            st.download_button(
                label=f"⬇️ Baixar Planilha (.csv) - {total_items} itens",
                data=csv_data,
                file_name=f"inventario_{slugify('_'.join(file_filter))}_{datetime.now().strftime('%Y%m%d_%H%M')}.csv",
                mime="text/csv",
                on_click="ignore"
            )

        with st.expander("Ver tabela completa"):
            df = pd.DataFrame(products)
            # Selecionar apenas as colunas que queremos exibir
            display_columns = ["category", "type", "name", "description", "price", "creation_date"]
            # Filtrar apenas as colunas que existem no dataframe
            available_columns = [col for col in display_columns if col in df.columns]
            st.dataframe(df[available_columns], width='stretch')

        for index, product in enumerate(products):
            # Numeração decrescente: o primeiro da lista mostra o total (ex: Item 71 de 71)
            item_number = total_items - index
            with st.container():
                col1, col2, col3 = st.columns([1, 3, 1])

                with col1:
                    if product['image_url']:
                        st.image(product['image_url'], width='stretch')
                    else:
                        st.error("Imagem não encontrada")

                with col2:
                    st.markdown(f"**Item {item_number}** de {total_items}")
                    st.subheader(product['name'])
                    st.caption(f"Categoria: {product['category'].upper()} | Tipo: {(product.get('type') or 'Não especificado').upper()}")
                    st.write(product['description'] or "Sem descrição")
                    st.metric("Valor",
                            format_brl(product.get('price')) if product.get('price') else "Não informado",
                            help="Valor em Reais")
                    st.caption(
                        f"Cadastrado em: {datetime.fromisoformat(product['creation_date'].replace('Z', '')).strftime('%d/%m/%Y %H:%M')}")

                with col3:
                    if product.get('qr_code_url'):
                        # Link direto para a URL pública (evita baixar o QR de cada produto a cada recarga da página)
                        st.link_button("⬇️ QR Code", qr_code_download_url(product))

                    # Botão de editar
                    edit_key = f"edit_{product['id']}"
                    if st.button("✏️ Editar", key=edit_key, type="primary"):
                        st.session_state['product_to_edit'] = product['id']

                    delete_key = f"del_{product['id']}"
                    if st.button("🗑️ Excluir", key=delete_key, type="secondary"):
                        st.session_state['product_to_delete'] = product['id']

                    if 'product_to_delete' in st.session_state and st.session_state['product_to_delete'] == product[
                        'id']:
                        st.warning("Tem certeza que deseja excluir este produto permanentemente?")
                        col_confirm, col_cancel = st.columns(2)

                        with col_confirm:
                            if st.button("✅ Confirmar Exclusão", key=f"confirm_{product['id']}"):
                                try:
                                    supabase.table('products').delete().eq('id', product['id']).execute()

                                    if product['image_url']:
                                        file_path_image = product['image_url'].split('/')[-1].split('?')[0]
                                        file_path_qr = f"{product['id']}_qrcode.png"
                                        supabase.storage.from_(bucket_name).remove([file_path_image, file_path_qr])

                                    st.success("Produto excluído com sucesso!")
                                    del st.session_state['product_to_delete']
                                    st.rerun()

                                except Exception as e:
                                    st.error(f"Erro ao excluir produto: {str(e)}")

                        with col_cancel:
                            if st.button("❌ Cancelar", key=f"cancel_{product['id']}"):
                                del st.session_state['product_to_delete']
                                st.rerun()

                # Formulário de edição
                if 'product_to_edit' in st.session_state and st.session_state['product_to_edit'] == product['id']:
                    with st.expander("✏️ Editar Produto", expanded=True):
                        with st.form(key=f"edit_form_{product['id']}"):
                            edit_name = st.text_input("Nome do Produto*", value=product['name'], max_chars=50)
                            edit_type = st.text_input("Tipo do Produto*", value=product.get('type') or '', max_chars=30)
                            edit_description = st.text_area("Descrição", value=product.get('description') or '', height=100)
                            edit_price = st.number_input(
                                "Valor (R$)*",
                                min_value=0.0,
                                value=float(product.get('price', 0)),
                                format="%.2f",
                                step=0.01
                            )

                            col_save, col_cancel_edit = st.columns(2)

                            with col_save:
                                save_button = st.form_submit_button("💾 Salvar", type="primary")

                            with col_cancel_edit:
                                cancel_button = st.form_submit_button("❌ Cancelar")

                            if save_button:
                                if not edit_name or not edit_type:
                                    st.error("Nome e Tipo são obrigatórios!")
                                else:
                                    result = update_product(
                                        product_id=product['id'],
                                        name=edit_name,
                                        product_type=edit_type,
                                        description=edit_description,
                                        price=float(edit_price)
                                    )
                                    if result:
                                        st.success("✅ Produto atualizado com sucesso!")
                                        del st.session_state['product_to_edit']
                                        st.rerun()

                            if cancel_button:
                                del st.session_state['product_to_edit']
                                st.rerun()

                st.divider()

        # Resumo no final da lista: valor total distribuído na quantidade de itens exibidos
        st.subheader("Resumo")
        col_total1, col_total2 = st.columns(2)
        col_total1.metric("Quantidade de itens", total_items)
        col_total2.metric("Valor total", format_brl(total_value))
        st.caption(f"{format_brl(total_value)} distribuídos em {total_items} itens")