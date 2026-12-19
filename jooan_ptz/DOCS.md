# JOOAN Local Control — documentação

## Configuração

### Posição de referência

Na JA-A12 com firmware 05.02.31.114, enquadre a cena, aguarde a parada e clique em **Salvar posição atual**. O App usa uma das seis vagas da câmera e reserva o nome `HA-Home-X-Y` com as coordenadas lidas. Mantenha esse nome. Para trocar o enquadramento, use **Remover referência**, mova e salve novamente. Os demais presets continuam disponíveis no aplicativo da câmera. Se o enquadramento já estiver cadastrado em outro preset, a câmera pode recusar a duplicata.

**Voltar à posição** faz uma consulta imediata. Para retorno automático, defina **Intervalo de retorno à posição** (`home_interval`) em segundos e reinicie o App. Por exemplo, `300` verifica a cada cinco minutos no primeiro heartbeat disponível. O padrão `0` permite usar apenas os botões. A verificação roda no backend mesmo com o painel fechado.

Quando X ou Y difere, o App pede o retorno e confere a posição reportada no heartbeat seguinte. O painel distingue pedido enviado, chegada confirmada e destino ainda não alcançado. A medição vem dos motores. Após recalibrar a câmera ou alterar sua montagem, confira o enquadramento pelo vídeo e salve a referência novamente.

### Opções do App

| Opção | Padrão | Descrição |
|---|---:|---|
| `camera_ip` | obrigatório | IP local literal da câmera |
| `camera_user` | `admin` | usuário local |
| `camera_password` | obrigatório | senha local HTTP/CGI |
| `http_port` | `80` | HTTP/CGI |
| `features_port` | `9898` | identificação de modelo, firmware, fuso e lentes |
| `rtsp_port` | `554` | vídeo e capturas |
| `onvif_port` | `8899` | PTZ e leitura UTC opcional |
| `validation_interval` | `30` | intervalo do heartbeat ICMP |
| `auto_sync_time` | `true` | sincronização UTC nas câmeras compatíveis |
| `utc_offset` | `camera` | mantém o fuso atual ou aplica o offset UTC selecionado |
| `debug` | `false` | logs adicionais com segredos mascarados |

Reinicie o App após mudar as opções.

## Painel e vídeo

O topo mostra conexão, modelo, firmware, fuso, último contato e sincronização UTC. Abaixo ficam as duas lentes e o PTZ. Os painéis de detecção, alertas, gravação, armazenamento, agendas e JSON bruto foram removidos.

Use **Iniciar vídeo leve** na lente desejada. O App abre `/live/ch00_1` ou `/live/ch01_1`, o substream original da câmera. O H.264 é copiado para MP4 fragmentado, sem recodificação, redimensionamento, mudança de bitrate ou filtro de FPS. O FFmpeg gera timestamps quando necessário ao contêiner; a imagem comprimida é preservada. Na unidade testada, ambos os substreams são 640×360; a resolução e cadência dependem do firmware.

A reprodução usa MediaSource e requer navegador compatível com o perfil H.264 recebido. Não há áudio. Se esse caminho não estiver disponível, use **Capturar frame**.

Existe somente uma sessão de vídeo por vez no App, inclusive entre navegadores. Para trocar de lente, pare o vídeo atual antes de iniciar o outro. O vídeo para ao sair da página ou ocultar a aba. Não há reconexão automática nem vídeo iniciado em segundo plano.

Durante o vídeo, as capturas adicionais ficam suspensas para não abrir outra sessão RTSP. O PTZ continua disponível com os mesmos comandos, velocidade ONVIF, fallback CGI e parada. A transmissão não mantém o bloqueio de comunicação usado pelos comandos PTZ.

**Parar vídeo** encerra o FFmpeg e libera a sessão. O timeout RTSP limita a espera quando a câmera deixa de responder. Outros consumidores, como NVRs, podem disputar os recursos da câmera. Pare o vídeo se houver instabilidade.

## Capturas e PTZ

**Capturar frame** e **Atualizar imagens** também usam os substreams `_1`. As capturas das lentes são sequenciais. Sem vídeo ativo, permanece o acompanhamento por frame da lente PTZ, limitado a aproximadamente 1 FPS, e as capturas após a parada.

Os comandos e eventos de movimento/parada PTZ foram preservados. A descoberta ONVIF continua no primeiro uso do PTZ, com fallback para CGI.

## Consultas à câmera

Na inicialização e recuperação de sessão, o CGI PTZ `stop` continua validando autenticação e `get_deviceFeatures` fornece a identificação essencial. As consultas `getPlatformID`, `getNetWorkState` e `getAPLanP2PSupport` foram retiradas. `RtspConf` é consultado apenas quando a mídia é solicitada, com cache no backend. O heartbeat permanece ICMP.

A resposta OEM da 9898 não oferece filtro de campos nesse caminho. O App conserva apenas modelo, firmware, fuso e quantidade de canais; não monta nem devolve os antigos painéis de estado/configurações.

## Sincronização automática de horário

**Sincronizar horário automaticamente** vem habilitado por padrão, inclusive em configurações sem essa chave. Instalações que já salvaram `false` mantêm essa escolha; ative a opção para usar a correção.

A checagem ocorre após a validação inicial e a cada cinco minutos, no próximo heartbeat disponível. Se `validation_interval` for maior que 300 segundos, ele limita essa frequência. A câmera precisa estar online, autenticada, sem movimento PTZ e com comunicação disponível.

O App compara **UTCDateTime** ONVIF com UTC do host. Tolera até cinco segundos. Acima disso, somente a **JA-A12 / 05.02.31.114** identificada recebe o CGI `66482`, com epoch UTC inteiro. Uma nova leitura ONVIF precisa confirmar o ajuste; ACK sozinho não basta.

Em **Fuso UTC da câmera**, `camera` mantém o fuso existente. Os demais valores selecionam os offsets aceitos pelo protocolo da câmera. Com a sincronização ligada, um fuso diferente é enviado pelo CGI `66357` e confirmado pela porta de identificação antes de conferir novamente UTC. Não se aplica o offset ao epoch enviado. Os campos OEM `LocalDateTime` e `TZ`, potencialmente incorretos, são ignorados. O seletor representa um offset fixo, sem escolha de cidade ou regras de horário de verão.

Mantenha o relógio do host correto. Não há consulta adicional à internet pelo add-on. Datas fora de 2018–2038 bloqueiam a escrita. Falhas ficam separadas da autenticação e só são tentadas novamente no próximo intervalo.

O log informa correções e falhas. `/api/status` inclui `time_sync`: estado, última checagem e diferença em segundos quando disponível, sem credenciais.

## Segurança

- Somente IPs locais são aceitos; não existe proxy genérico de URL ou CGI.
- Vídeo aceita somente `ch00_1` e `ch01_1`; credenciais ficam no backend.
- Não há alteração de firmware, rede, Wi-Fi ou qualidade configurada na câmera.
- Além do PTZ existente, a sincronização automática escreve horário e, se selecionado, fuso. Ela vem habilitada e pode ser desligada nas opções.
- O App não substitui o isolamento da câmera no roteador.

Veja a [validação de UTC](../docs/TIME-SYNC-VALIDATION.md) e a [validação do painel/vídeo](../docs/VIDEO-VALIDATION-0.18.12.md).
