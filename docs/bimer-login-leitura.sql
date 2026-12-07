-- Login do SQL Server só para o sistema de guias: lê apenas as tabelas que a integração usa.
-- Rodar no SQL Server do Bimer (192.168.0.60) com um usuário administrador, no SSMS.
-- Troque a senha abaixo por uma senha forte antes de rodar, e coloque a mesma em BIMER_SQL_SENHA na stack.

USE master;
CREATE LOGIN guias_leitura WITH PASSWORD = 'TROQUE-POR-UMA-SENHA-FORTE', CHECK_POLICY = ON, DEFAULT_DATABASE = CASADASFECHADURAS_nova;
GO

USE CASADASFECHADURAS_nova;
CREATE USER guias_leitura FOR LOGIN guias_leitura;
GO

-- Notas, XML autorizado, DIFAL por item e devoluções
GRANT SELECT ON dbo.Documento                       TO guias_leitura;
GRANT SELECT ON dbo.DocumentoNFEletronica           TO guias_leitura;
GRANT SELECT ON dbo.DocumentoItemValores            TO guias_leitura;
GRANT SELECT ON dbo.DocumentoItem                   TO guias_leitura;
GRANT SELECT ON dbo.LoteDocDevolucao                TO guias_leitura;
GRANT SELECT ON dbo.PedidoDeVendaItem_DocumentoItem TO guias_leitura;
-- Títulos a pagar (não lançar duas vezes e saber se a guia foi paga)
GRANT SELECT ON dbo.APagar                          TO guias_leitura;
-- Cadastros usados na tela de configuração (fornecedor, natureza e forma de pagamento do título)
GRANT SELECT ON dbo.Pessoa                          TO guias_leitura;
GRANT SELECT ON dbo.PessoaCategoria                 TO guias_leitura;
GRANT SELECT ON dbo.Categoria                       TO guias_leitura;
GRANT SELECT ON dbo.NaturezaLancamento              TO guias_leitura;
GRANT SELECT ON dbo.FormaPagamento                  TO guias_leitura;
GO

-- Conferência: deve listar só as 12 tabelas acima, todas com SELECT
SELECT OBJECT_NAME(major_id) tabela, permission_name
FROM sys.database_permissions WHERE grantee_principal_id = USER_ID('guias_leitura');
