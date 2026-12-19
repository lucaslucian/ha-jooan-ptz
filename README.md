# JOOAN Local Control

![JOOAN Local Control](docs/images/jooan-local-control-logo.svg)

Controle de câmeras JOOAN/CAM720 pela LAN no Home Assistant. Versão **0.19.0**, para amd64 e aarch64.

## Instalação

[![Adicionar repositório ao Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Flucaslucian%2Fha-jooan-ptz)

1. Adicione `https://github.com/lucaslucian/ha-jooan-ptz` aos repositórios da loja de Apps.
2. Instale **JOOAN Local Control**.
3. Configure IP, usuário e senha local da câmera nas opções.
4. Inicie o App e abra o painel.

## Painel e vídeo

As informações essenciais ficam no topo: conexão, modelo, firmware, fuso, último contato e sincronização UTC. Abaixo ficam as duas lentes e o PTZ.

Use **Iniciar vídeo leve** para abrir o substream de baixa resolução da própria câmera (`ch00_1` ou `ch01_1`). O H.264 é somente reempacotado para o navegador: **sem recompressão, redimensionamento ou filtro de FPS**. O modo é opcional, sem áudio e com uma lente por vez. Pare o vídeo antes de trocar de lente ou capturar frames.

Os comandos, velocidade, fallback e parada do PTZ foram preservados. Sem vídeo ativo, continuam as capturas sob demanda e o acompanhamento da lente PTZ por frame.

Foram removidos os painéis de detecção, alertas, gravação, armazenamento, agendas e configurações brutas, além das consultas exclusivas de plataforma/rede/capabilities LAN. A identificação essencial e a checagem opcional de hora permanecem.

## Horário automático

Veja também a [configuração da posição de referência e do retorno periódico](jooan_ptz/DOCS.md#posição-de-referência).

**Sincronizar horário automaticamente** vem habilitado por padrão. Compara UTC com o host ao iniciar e a cada cinco minutos (ou no próximo heartbeat), corrige diferenças acima de cinco segundos e confirma por ONVIF nas câmeras compatíveis. A opção pode ser desligada.

Em **Fuso UTC da câmera**, selecione o offset desejado ou mantenha **camera** (manter o fuso atual), o padrão. O ajuste de fuso acompanha a sincronização automática e exige confirmação por leitura. Reinicie o App após mudar as opções. O instante enviado continua em UTC; mantenha o relógio do host correto.

## Limites e documentação

O vídeo exige navegador com MediaSource/H.264. A câmera precisa oferecer o substream; a unidade testada fornece 640×360. Outros clientes RTSP/NVR podem disputar seus recursos, mesmo com uma única sessão no App.

Credenciais permanecem no backend. Não há alteração de firmware, rede, Wi-Fi ou qualidade configurada na câmera. Mantenha o isolamento no roteador.

- [Configuração e funcionamento](jooan_ptz/DOCS.md)
- [Histórico de versões](jooan_ptz/CHANGELOG.md)
- [Teste de sincronização UTC](docs/TIME-SYNC-VALIDATION.md)
- [Teste de painel e vídeo](docs/VIDEO-VALIDATION-0.18.12.md)
