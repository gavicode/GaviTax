# Segurança

Se encontrar uma falha de segurança (por exemplo, um XML que faça o leitor travar, consumir memória sem limite ou executar algo), **não abra uma issue pública**. Use o [relato privado de vulnerabilidade do GitHub](https://github.com/gavicode/GaviTax/security/advisories/new) ou escreva para `contato@gavicode.com`, sem dados reais de clientes.

*Found a security problem? Please do not open a public issue. Use the private report above or write to `contato@gavicode.com`. English is welcome.*

Proteções que já existem:

- XML com `DOCTYPE`/`ENTITY` é recusado em qualquer codificação (evita XXE e "billion laughs");
- limite de 20 MB por XML e de 200 mil arquivos por .zip; nada é extraído para o disco;
- a página web não envia dados para nenhum servidor e usa uma Content-Security-Policy restritiva;
- o CSV exportado neutraliza fórmulas (proteção contra CSV injection).
