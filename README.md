# JOOAN Local Control

Controle câmeras JOOAN/CAM720 pela rede local no Home Assistant. O App é instalado pela loja do Home Assistant, sem HACS, e oferece controle PTZ, vídeo das duas lentes e sincronização de horário.

## Instalação

[![Adicionar repositório ao Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Flucaslucian%2Fha-jooan-ptz)

1. Clique no botão acima e confirme a inclusão do repositório.
2. Na loja de Apps, instale **JOOAN Local Control**.
3. Nas opções, informe o IP, o usuário e a senha local da câmera.
4. Inicie o App e abra o painel.

## Uso

- **Movimento e vídeo.** Use as setas para mover a câmera. O painel usa ONVIF com velocidade ajustável e recorre ao CGI quando necessário. Selecione uma lente para assistir ao vídeo H.264 ou capturar uma imagem.
- **Posição de referência.** Enquadre a cena e clique em **Salvar posição atual**. Para conferir o enquadramento a cada cinco minutos e corrigir desvios, defina `home_interval` como `300` e reinicie o App. O padrão `0` mantém o retorno manual.
- **Horário.** A sincronização UTC vem ativa. A opção `utc_offset` mantém o fuso da câmera por padrão.

O App oferece suporte a **amd64** e **aarch64**. A posição de referência e o ajuste automático do relógio exigem uma **JA-A12 com firmware 05.02.31.114**.

[Guia de configuração](jooan_ptz/DOCS.md) · [Histórico de versões](jooan_ptz/CHANGELOG.md)
