# DIFAL / GNRE Generator

Sistema web para geração automática de guias de recolhimento de DIFAL (EC 87/2015).

- **GNRE** — demais estados via WebService nacional (gnre.pe.gov.br)
- **DARE-ICMS SP** — São Paulo via Web API DARE-ICMS da SEFAZ-SP (receitas 101-6 DIFAL e 103-0 FECOEP)
- **DUA-e ES** — Espírito Santo via WebService da SEFAZ-ES

## Funcionalidades

- Geração a partir de **XML NF-e** (NFe / nfeProc), **formulário manual** ou **API JSON**
- Cadastro de empresas emitentes com dados e certificado A1
- Upload de certificado PFX/P12 — extraído e armazenado com segurança
- Cálculo automático de DIFAL e FECP por UF (alíquotas configuradas)
- Roteamento automático SP → DARE-ICMS | ES → DUA-e | demais UFs → GNRE
- API REST com Swagger UI em `/docs`

---

## Deploy via Portainer

### Pré-requisitos no servidor

1. **Postgres** já rodando em algum container/stack Docker
2. Criar banco e usuário para a aplicação:

```sql
CREATE USER gnre_user WITH PASSWORD 'senha_forte';
CREATE DATABASE gnre_db OWNER gnre_user;
```

3. Anotar o **nome da rede Docker** onde o Postgres está:
   - Portainer → **Networks** → copie o nome da rede do container Postgres

### Variáveis de ambiente (obrigatórias)

| Variável | Descrição | Exemplo |
|---|---|---|
| `DATABASE_URL` | String de conexão PostgreSQL | `postgresql://gnre_user:senha@postgres:5432/gnre_db` |
| `POSTGRES_NETWORK` | Nome da rede Docker do Postgres | `postgres_network` |
| `GNRE_AMBIENTE` | `1` = Produção, `2` = Homologação | `2` |

### Variáveis opcionais

| Variável | Padrão | Descrição |
|---|---|---|
| `PORT` | `8000` | Porta da aplicação |
| `GNRE_RECONSULTA_MIN` | `5` | De quantos em quantos minutos o sistema reconsulta sozinho as guias GNRE em `processando` criadas nos últimos 3 dias (algumas UFs levam 20–60 min). `0` desliga. O botão/endpoint manual reconsulta todas |
| `SP_DARE_AMBIENTE` | _(GNRE_AMBIENTE)_ | Ambiente da API DARE-SP: `1` produção, `2` homologação (DARE sem validade) |
| `SP_DARE_API_KEY_PROD` / `SP_DARE_API_KEY_HML` | _(vazio)_ | Chaves da Web API DARE-ICMS, uma por ambiente. Sem a chave do ambiente, o sistema volta à automação do portal (CAPTCHA) |
| `DUA_ES_AMBIENTE` | `1` | Ambiente do DUA-e ES, separado do GNRE. A SEFAZ-ES não tem homologação e não exige credenciamento (resposta de 23/10/2026): manter `1`. As guias do ES são sempre reais |
| `BIMER_SQL_SERVIDOR` / `BIMER_SQL_PORTA` / `BIMER_SQL_BANCO` / `BIMER_SQL_USUARIO` / `BIMER_SQL_SENHA` | _(vazio)_ / `1433` / `CASADASFECHADURAS_nova` | Leitura do banco do Bimer para a integração (login só leitura: [docs/bimer-login-leitura.sql](docs/bimer-login-leitura.sql)). Sem servidor, a integração não roda |
| `BIMER_API_URL` / `BIMER_API_USUARIO` / `BIMER_API_SENHA` | `http://192.168.0.60:8084` | Usuário da API do Bimer que lança o título a pagar de cada guia (permissão de incluir títulos a pagar). Usuário de aplicação (bimerapi): preencher também `BIMER_API_CLIENT_ID`, `BIMER_API_CLIENT_SECRET` e `BIMER_API_NONCE` (login em `/oauth/token`) |
| `BIMER_INTERVALO_MIN` | `10` | De quantos em quantos minutos o sistema lê o Bimer. `0` desliga |
| `SP_DARE_CODIGO_DIFAL` | `064-2` | Código de receita DARE para DIFAL no portal SP |
| `SP_PLAYWRIGHT_TIMEOUT` | `30` | Timeout (segundos) para automação do portal SP |
| `CERT_PATH` | _(vazio)_ | Caminho do cert.pem global (use o cadastro por empresa via UI) |
| `KEY_PATH` | _(vazio)_ | Caminho do key.pem global |

> **Nota sobre certificados:** prefira cadastrar o certificado A1 por empresa na interface web (aba **Empresas**). O `CERT_PATH`/`KEY_PATH` é um fallback global.

### Passos no Portainer

1. **Stacks** → **Add Stack**
2. Selecione **Repository** e aponte para este repositório
   - Compose path: `portainer-stack.yml`
3. Em **Environment variables**, adicione as variáveis da tabela acima
4. **Deploy the stack**

O sistema cria as tabelas do banco automaticamente na primeira inicialização.

### Volume de dados

O volume `gnre_certs` é criado automaticamente e persiste:
- Certificados A1 das empresas cadastradas (arquivos PEM)
- Banco SQLite (quando `DATABASE_URL` não estiver configurado)

---

## Desenvolvimento local

```bash
# 1. Criar ambiente virtual e instalar dependências
python -m venv .venv
.venv\Scripts\activate          # Windows
pip install -r requirements.txt
playwright install chromium

# 2. Configurar variáveis
cp .env.example .env
# edite .env conforme necessário

# 3. Iniciar (SQLite por padrão, sem precisar de Postgres)
python backend/main.py
# Acesse: http://localhost:8000
```

### Ou com Docker + Postgres local

```bash
docker compose up --build
# Acesse: http://localhost:8000
```

---

## Estrutura do projeto

```
gnre/
├── backend/
│   ├── main.py              # FastAPI app
│   ├── database.py          # SQLAlchemy (PostgreSQL / SQLite)
│   ├── models.py            # Pydantic schemas
│   ├── nfe_parser.py        # Parser XML NF-e 4.0
│   ├── uf_config.py         # Alíquotas e códigos GNRE por UF
│   ├── difal_calculator.py  # Cálculo DIFAL / FCP
│   ├── gnre_service.py      # Geração XML GNRE + WebService SOAP
│   ├── gnre_config.py       # Regras por UF via GnreConfigUF (cache 24h)
│   ├── dare_es_service.py   # DUA-e ES (WebService SEFAZ-ES)
│   ├── dare_sp_service.py   # Automação DARE-ICMS SP (Playwright)
│   ├── guide_router.py      # Roteamento por UF
│   ├── empresa_router.py    # CRUD empresas + certificados
│   └── cert_manager.py      # Upload e extração de PFX/P12
├── frontend/
│   └── index.html           # SPA (vanilla JS)
├── docs/
│   └── API.md               # Guia de integração da API
├── Dockerfile
├── docker-compose.yml       # Dev local com Postgres
├── portainer-stack.yml      # Produção via Portainer
└── .env.example
```

---

## API

**Guia completo de integração (campos obrigatórios, exemplos, status): [docs/API.md](docs/API.md)**

Documentação interativa disponível em `/docs` (Swagger UI) após iniciar o servidor.

Endpoints principais:

| Método | Rota | Descrição |
|---|---|---|
| `POST` | `/api/gerar/json` | Gerar guias a partir de JSON (uma NF-e por chamada) |
| `POST` | `/api/gerar/xml` | Gerar guias a partir do XML da NF-e |
| `GET` | `/api/guias` | Histórico de guias emitidas (busca por NF, chave, destinatário) |
| `GET` | `/api/gnre/resultado/{recibo}` | Reconsultar lote que ficou `processando` |
| `GET` | `/api/gnre/config/{uf}/{receita}` | Regras da UF no portal GNRE |
| `GET` | `/api/empresas` | Listar empresas cadastradas |
| `POST` | `/api/empresas` | Cadastrar / atualizar empresa |
| `POST` | `/api/empresas/{cnpj}/certificado` | Upload do certificado A1 (PFX) |

---

## Observações sobre o GNRE WebService

Manual oficial: *Manual de Integração do Contribuinte GNRE v2.17* (gnre.pe.gov.br → Downloads).

O envio automático requer:
1. **Certificado A1 (e-CNPJ)** cadastrado na empresa (aba Empresas)
2. CNPJ habilitado em gnre.pe.gov.br → Automação → *Solicitar uso do WebService*
   (pedido separado para produção e para homologação em www.testegnre.pe.gov.br)
3. `GNRE_AMBIENTE=2` (homologação, guias sem valor) ou `GNRE_AMBIENTE=1` (produção)

Endereços dos WebServices (seção 4 do manual):
- Produção: `https://www.gnre.pe.gov.br/gnreWS/services/...`
- Homologação: `https://www.testegnre.pe.gov.br/gnreWS/services/...` (sem a porta 444; o
  certificado do servidor de testes não confere com o hostname, por isso a verificação SSL
  fica desligada só em homologação)

**Receitas usadas:** `100102` — ICMS Consumidor Final Não Contribuinte Outra UF por Operação (DIFAL)
e `100129` — FCP por Operação. As regras de preenchimento de cada UF (documento de origem,
referência, campos extras, detalhamento, FCP no mesmo guia) são consultadas no serviço
**GnreConfigUF** e guardadas em `data/gnre_config_cache.json` por 24h. A tabela de
`backend/uf_config.py` só é usada quando não há certificado para consultar o portal.

SP e ES não estão habilitados no GNRE (GnreConfigUF retorna 999): SP usa DARE-ICMS e ES usa DUA-e.

## SP — Web API DARE-ICMS

Liberada em 04/12/2026 pela SEFAZ-SP (contato: api_dare_icms@fazenda.sp.gov.br). Código em
`backend/dare_sp_api.py`.

- Homologação `https://apigateway-hml.fazenda.sp.gov.br/dare-icms` · Produção `https://apigateway.fazenda.sp.gov.br/dare-icms`
- Cabeçalho `api-key` (chave diferente por ambiente). Swagger: `/dare-icms/swagger/v1/swagger.json` (também com a chave).
- `POST /dare-unitario/emitir`: devolve `codigoBarra44/48`, `pixCopiaCola`, `numeroControleDarePrincipal` e o PDF
  (`documentoImpressao`). Vencimento em fim de semana/feriado é adiado pela SEFAZ e o sistema grava a data devolvida.
- DIFAL: receita 101-6 / serviço 10101 (outra UF, sem cadastro em SP). FECOEP: 103-0 / 1030, só quando houver FCP.
- O servidor de homologação não envia o certificado intermediário: a cadeia oficial do Let's Encrypt
  (YE1 + Root YE por X2) está em `backend/certs/sp_hml_chain.pem` e é somada ao certifi. A verificação TLS fica ligada.

## ES — DUA-e

A SEFAZ-ES confirmou (04/12/2026) que o certificado da empresa já tem cadeia válida nos servidores. Não há
credenciamento nem homologação: as guias saem direto em produção (`DUA_ES_AMBIENTE=1`).

---

## Integração com o Bimer

Aba **Notas do Bimer**. A cada `BIMER_INTERVALO_MIN` o sistema:

1. **Lê no SQL do Bimer** (só leitura) as NF-e autorizadas (`Documento.StNFEletronica` I/U), não canceladas,
   com DIFAL/FCP (`DocumentoItemValores`) e emitidas a partir da data de início configurada.
2. **Decide pelo XML autorizado** (`DocumentoNFEletronica.DsXMLSEFAZImpresso`): cStat 100/150, saída (`tpNF=1`),
   normal (`finNFe=1`), interestadual (`idDest=2`), consumidor final (`indFinal=1`), não contribuinte
   (`indIEDest` 9 ou 2), UF destino diferente e `vICMSUFDest + vFCPUFDest > 0`. Devoluções, entradas, vendas a
   contribuinte e vendas no RS ficam como "Sem guia" com o motivo.
3. **Espera a carência** (padrão 60 min após a autorização) e confere de novo se a nota foi cancelada.
   Modo **assistido**: a nota fica "Falta emitir" até alguém clicar. Modo **automático**: emite sozinho
   (até 20 por leitura; erro tenta de novo até 3 vezes).
4. **Acompanha** cancelamento e devolução por 120 dias. A NF de devolução não traz a chave da venda: o vínculo é
   NF de devolução → `LoteDocDevolucao` → pedido de venda (`PedidoDeVendaItem_DocumentoItem`) ou documento → venda.
   Guia de NF cancelada aparece como "NF cancelada — não pagar"; venda devolvida, como "pedir restituição".
5. **Lança o título a pagar** de cada guia gerada em produção pela API do Bimer (`POST /api/titulosAPagar`):
   número `NF{nº}-{UF}-D` (DIFAL) ou `-F` (FCP), fornecedor, natureza e forma de pagamento configurados na tela,
   código de barras, vencimento da guia e, na observação, chave da NF-e e nº de controle da guia. Antes de lançar,
   procura o número no `APagar`: nunca lança duas vezes. NF cancelada não recebe título. A API do Bimer não
   exclui títulos: se precisar, exclua pela tela do Bimer.
6. **Lê a baixa** do título no Bimer: a guia mostra "pago em dd/mm/aaaa".

O XML da nota não é guardado no sistema de guias: é lido do Bimer na hora de emitir.

---

## Acesso e segurança

**Endereço:** https://guias.adrofecha.com.br, só da rede da loja.

- Sem porta publicada no servidor: o acesso passa só pelo Traefik (HTTPS com Let's Encrypt).
  Não existe mais `http://192.168.0.110:8002`.
- Middleware `gnre_somente_lan` (ipallowlist `192.168.0.0/24`, variável `LAN_PERMITIDA`):
  quem vem de fora da rede recebe 403 antes de chegar ao login.
- DNS: registro A público `guias` → IP público do servidor (necessário para o Let's Encrypt
  emitir o certificado) e estático no MikroTik `guias.adrofecha.com.br` → `192.168.0.110`.
- Atrás do HTTPS, o cookie de sessão sai `Secure` + `SameSite=Strict`. O uvicorn aceita
  `X-Forwarded-For/Proto` (`FORWARDED_ALLOW_IPS`, padrão `*`, porque só o Traefik alcança
  o container), então o bloqueio por tentativas usa o IP real de quem acessa.

- A interface e a API exigem autenticação. `/api/status` continua público (healthcheck).
- **Primeiro acesso:** sem nenhum usuário cadastrado, a tela pede a criação do administrador.
  Faça isso logo após o primeiro deploy. Alternativa: definir `GNRE_ADMIN_LOGIN` e
  `GNRE_ADMIN_SENHA` no Portainer; o admin é criado na inicialização se não houver usuários.
- Perfis: **administrador** (empresas, certificado, usuários, tokens, backup) e
  **operador** (emitir, consultar e imprimir guias).
- Sessão por cookie HttpOnly, válida por 12h e renovada com o uso. Após 5 senhas erradas,
  o IP fica bloqueado por 5 minutos.
- ERP: token de API (`Authorization: Bearer <token>`) criado em **Usuários e acesso**.
  Detalhes em [docs/API.md](docs/API.md).

## Backup

Tela **Backup** (administradores):

- **Fazer backup agora:** gera e já baixa o arquivo no computador onde a tela está aberta.
- **Backup automático:** escolha dias da semana e horários (horário de Brasília) e quantos backups guardar.
- **Senha de proteção:** com senha, o backup é cifrado (`.gnrebak`). É recomendado, porque o
  backup inclui o certificado A1. Sem a senha não é possível restaurar.
- **Restaurar:** envie um arquivo de backup para substituir todos os dados (guias, empresas,
  usuários, tokens e certificados).
- Os arquivos ficam em `data/backups`, dentro do volume persistente `gnre_certs` (`/app/data`).
  O formato não depende do banco, então serve para migrar entre servidores (Postgres ou SQLite).
