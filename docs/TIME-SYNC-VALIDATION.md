# Validação da sincronização UTC na versão 0.18.11
  
  Na JA-A12 com firmware 05.02.31.114, a leitura ONVIF identificou um relógio atrasado. Após o ajuste UTC pelo CGI 66482, uma leitura independente por ONVIF confirmou uma diferença inferior a um segundo. Uma segunda chamada retornou `in_sync` e dispensou nova escrita. O fuso lido na porta 9898 permaneceu estável.
  
  Os testes automatizados cobriram a comparação em UTC, o bloqueio de firmware desconhecido, respostas inválidas, falhas de leitura e o intervalo entre tentativas. A execução periódica foi verificada em testes locais. A persistência após corte de energia ficou fora do escopo dessa validação.
  
  [Configuração atual do relógio](../jooan_ptz/DOCS.md)
  