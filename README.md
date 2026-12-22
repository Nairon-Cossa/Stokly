# Stokly 1.1.0

Stokly é um SaaS de controlo de stock para takeaways, hamburguerias, cafés, bares, pastelarias e pequenos estabelecimentos. A aplicação é multiempresa, em português, usa Metical (MT) e apresenta datas no fuso de Moçambique.

## O que esta versão inclui

- Perfis separados de Super Administrador, Patrão e Funcionário, com autorização aplicada no servidor/API.
- Palavra-passe alterável, recuperação por e-mail com token de utilização única e validade de 30 minutos.
- Sessões com cookie HttpOnly/SameSite, 30 minutos de inactividade e duração absoluta máxima de 12 horas.
- Registo de actividade, movimentos e operadores.
- SQLite para instalação local; PostgreSQL para alojamento multiempresa.
- Backups automáticos diários, retenção local, cópia opcional para armazenamento S3-compatível e script de restauro.
- Movimentos com motivo, histórico filtrável e paginação.
- Anulação de vendas, devoluções parciais e prevenção de vendas duplicadas através de chave de idempotência.
- Conversão de unidades de massa (kg/g) e volume (L/ml); unidades incompatíveis são recusadas.
- Subscrição com 14 dias de teste, cinco dias de tolerância, notificações por e-mail e suspensão automática após a tolerância.
- Excel com modelo, pré-visualização por linha, detecção de duplicados/erros, importação e exportação por período.
- PWA instalável, com interface adaptada a telemóveis.

## Instalação local no Windows

1. Instale Python 3.11 ou superior.
2. Extraia o ZIP para uma pasta nova. Não substitua a pasta da versão anterior antes de fazer backup.
3. Se já utilizava o Stokly 1.0.0 e pretende conservar os seus dados, copie o ficheiro `data\stokly.sqlite3` da instalação antiga para `data\stokly.sqlite3` na nova pasta. Não copie a pasta `.venv`.
4. Abra o PowerShell na nova pasta e execute:

```powershell
powershell -ExecutionPolicy Bypass -File .\iniciar.ps1
```

5. Na primeira instalação, introduza o e-mail e a palavra-passe do Super Administrador. Abra `http://127.0.0.1:8000`.

A base SQLite é migrada automaticamente na primeira execução. As sessões antigas são invalidadas por segurança; todos os utilizadores terão de iniciar sessão novamente. Os dados de empresas, produtos, receitas, vendas, movimentos e funcionários são preservados.

O script local configura um modo de desenvolvimento para recuperação de palavra-passe: sem SMTP, o token de recuperação é apresentado no ecrã. Isto destina-se apenas ao computador local. Não active `STOKLY_RESET_TOKEN_IN_RESPONSE=1` num servidor público.

## Permissões

| Área | Super Administrador | Patrão | Funcionário |
|---|---|---|---|
| Empresas e subscrições | Todas | Apenas a própria | Não |
| Stock e quantidades | Não consulta stock dos clientes | Total | Consulta quantidades activas |
| Custos e margens | Não | Sim | Não |
| Produtos e receitas | Não | Sim | Consulta menu e preço de venda |
| Vendas | Não | Todas, com margem e devoluções | Regista e consulta as próprias |
| Compras e inventário físico | Não | Sim | Não |
| Desperdícios | Não | Sim | Regista os próprios |
| Fornecedores, Excel, relatórios e actividade | Não | Sim | Não |
| Funcionários | Não | Sim | Não |

O funcionário tem uma interface operacional simplificada. Não basta esconder elementos visuais: os endpoints restritos também devolvem 403 quando chamados directamente. Os dados de cada empresa são isolados por `company_id`.

## Operação do stock

- **Artigos:** escolha uma unidade de referência para o stock. Para carne, pode usar kg e lançar uma compra em g; para líquidos, pode usar L e lançar em ml. O Stokly converte as quantidades para a unidade base do artigo. `un`, `cx` e `pct` são categorias distintas e não são convertidas entre si.
- **Custo de compra:** o custo é indicado por unidade seleccionada. Exemplo: se o artigo estiver em kg e comprar em g, indique o custo por grama. Para 500 g que custam 50 MT, o custo unitário indicado é 0,10 MT/g.
- **Receitas:** pode indicar, por exemplo, 150 g de carne num artigo cuja unidade de stock é kg. O sistema normaliza a receita para a unidade do artigo e desconta-a automaticamente nas vendas.
- **Contagem:** a quantidade introduzida é o saldo físico absoluto, não a diferença. É obrigatório indicar um motivo para cada ajuste. Funcionários não podem ajustar inventário.
- **Devoluções:** uma devolução parcial reduz a receita reconhecida. Por segurança, não repõe ingredientes automaticamente: comida preparada não deve voltar ao stock. O patrão pode assinalar que o artigo regressou em condições de venda para repor stock; esta reposição cria um novo lote sem data de validade, por isso só deve ser usada para artigos fechados e revendáveis. A anulação total de uma venda repõe as quantidades nos lotes originais, preservando a validade, e só é permitida antes de qualquer devolução parcial. Vendas criadas antes desta actualização podem ser anuladas integralmente, mas não suportam devolução parcial porque não guardam a fotografia histórica da receita.
- **Vendas duplicadas:** cada venda recebe uma chave de idempotência no navegador. Se o pedido for repetido após uma falha de rede, o servidor devolve a venda já criada em vez de descontar o stock novamente.
- **Relatórios:** mostram receita líquida de devoluções, custo dos ingredientes que não foram repostos, margem bruta, compras, desperdício, pagamentos e consumo. Margem bruta não é lucro líquido e não inclui renda, salários, impostos ou outras despesas.

## Excel

Descarregue o modelo e preencha as colunas `codigo`, `nome`, `categoria`, `unidade`, `stock_minimo`, `custo_unitario`, `stock_inicial`. O limite é 5.000 linhas e 5 MB. A pré-visualização mostra linha, código, nome, estado e motivo. A importação só é permitida depois de corrigir linhas inválidas ou duplicadas. Códigos existentes podem actualizar descrição, categoria, stock mínimo e custo; a importação não altera a quantidade existente nem a unidade. Use movimentos/contagem para ajustar stock. A exportação de relatórios e movimentos aceita datas.

## Segurança, recuperação e e-mail

Em produção, configure SMTP para recuperação de palavra-passe e notificações de subscrição. Exemplo de variáveis:

- `STOKLY_SMTP_HOST`, `STOKLY_SMTP_PORT`
- `STOKLY_SMTP_USER`, `STOKLY_SMTP_PASSWORD`
- `STOKLY_SMTP_STARTTLS=1`
- `STOKLY_MAIL_FROM`
- `STOKLY_PUBLIC_URL=https://stokly.seudominio.co.mz`

O endpoint de recuperação responde com uma mensagem genérica para não revelar se um e-mail está registado. Sem SMTP, a recuperação não pode entregar o link por e-mail. Configure e teste SMTP antes de vender o serviço.

## Subscrições

O plano comercial base é 1.000 MT/mês. Cada empresa começa com 14 dias de teste e tem cinco dias de tolerância depois da data de renovação. O sistema envia avisos 7, 3 e 1 dia antes, na data de vencimento e durante o período de tolerância. Depois da tolerância, suspende o acesso automaticamente. A confirmação de pagamento pelo Super Administrador reativa a empresa sem apagar os dados. A cobrança M-Pesa/e-Mola continua manual; não existe integração com APIs financeiras nesta versão.

## Desenvolvimento e testes locais

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
node --check .\static\app.js
```

Os 24 testes automatizados cobrem isolamento multiempresa, permissões API, sessão inactiva, recuperação de palavra-passe, idempotência, stock, receitas, conversões de unidades, devoluções, lotes, relatórios, Excel e subscrições. O teste de navegador está em `tests/browser_smoke.py`; execute-o num computador com Playwright e Chromium. O código PostgreSQL e as traduções SQL foram verificados, mas não foi possível ligar a um servidor PostgreSQL real neste ambiente; faça esse teste de integração antes do deploy.

## Produção: Docker + PostgreSQL

1. Copie `.env.example` para `.env`.
2. Defina palavras-passe longas e únicas em `STOKLY_ADMIN_PASSWORD` e `POSTGRES_PASSWORD`. Use uma palavra-passe alfanumérica para a ligação inicial ou faça URL-encode de caracteres especiais em `DATABASE_URL`.
3. Configure `STOKLY_PUBLIC_URL`, `STOKLY_ORIGIN`, `STOKLY_SECURE_COOKIE=1`, SMTP e, para cópia externa, as variáveis S3.
4. Execute:

```bash
docker compose up -d --build
```

O serviço Stokly liga-se ao PostgreSQL 16 do Compose. O porto da aplicação fica limitado a `127.0.0.1:8000`; coloque Caddy/Nginx ou outro proxy HTTPS à frente. Não exponha HTTP directamente à Internet. Mantenha `STOKLY_PUBLIC_SIGNUP=0` e crie os clientes no painel Super Administrador, se quiser controlar a entrada de novas empresas. Proteja `.env` e não o envie para GitHub.

### Migrar os dados locais para PostgreSQL

Pare a aplicação local e faça uma cópia do ficheiro SQLite. Configure `STOKLY_DB` para o caminho desse ficheiro e `DATABASE_URL` para a base PostgreSQL vazia. Execute:

```bash
python migrate_sqlite_to_postgres.py
```

O script pede confirmação, cria o esquema actual, copia os dados de negócio numa transacção e ajusta as sequências. Sessões e tokens de recuperação não são copiados; todos terão de iniciar sessão novamente. Preserve o SQLite original e valide os dados no PostgreSQL antes de eliminar qualquer cópia.

## Backups e restauro

O agendador executa manutenção de subscrições às 03:15 e backup às 03:45 (fuso `Africa/Maputo`). O backup local fica em `STOKLY_BACKUP_DIR` e mantém, por defeito, 30 dias. Em PostgreSQL usa `pg_dump`; em SQLite usa a API de backup consistente e verifica a integridade.

Para cópia externa, configure `STOKLY_BACKUP_S3_BUCKET`, `STOKLY_BACKUP_S3_ENDPOINT` (se aplicável), `STOKLY_BACKUP_S3_ACCESS_KEY`, `STOKLY_BACKUP_S3_SECRET_KEY`, `STOKLY_BACKUP_S3_REGION` e `STOKLY_BACKUP_S3_PREFIX`. Sem estas credenciais, o backup permanece apenas no armazenamento local.

Para criar backup manual:

```bash
python backup.py
```

Para restaurar, pare primeiro o serviço, preserve o estado actual e execute:

```bash
python restore.py caminho/para/stokly-AAAA.dump
# ou caminho/para/stokly-AAAA.sqlite3
```

O script exige escrever `RESTAURAR` antes de substituir os dados. Para PostgreSQL, `pg_restore` é utilizado; para SQLite, a integridade do ficheiro é verificada antes da substituição. Para restaurar um backup que esteja apenas no S3, descarregue-o primeiro para o servidor. Faça ensaios regulares de restauro; backup sem teste de restauro não é suficiente.

## Limites conhecidos antes de comercialização

- É necessário configurar e testar SMTP e armazenamento S3; estas credenciais não são incluídas.
- A cópia externa depende do serviço S3-compatível e da conectividade do servidor.
- A aplicação não emite factura fiscal, não substitui contabilidade e não inclui folha salarial.
- Não processa pagamentos M-Pesa/e-Mola; os pagamentos de subscrição são confirmados manualmente.
- A aplicação exige internet para sincronizar. A PWA pode ser instalada, mas não funciona como sistema offline.
- O ambiente de desenvolvimento bloqueou a navegação local do Chromium por política administrativa; a sintaxe JS e os testes backend foram executados. Faça o teste de aceitação em desktop e telefone antes de colocar clientes em produção.
- Não foi efectuado deploy público nem teste de carga/penetração independente.
