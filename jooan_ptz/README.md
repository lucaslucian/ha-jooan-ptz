# JOOAN Local Control

![JOOAN Local Control](logo.png)

Controle local de câmeras JOOAN/CAM720 pelo Home Assistant.

- Informações essenciais no topo, sem painéis de configurações brutas.
- Duas lentes com captura manual e vídeo do substream original, uma lente por vez.
- H.264 sem recompressão, redução adicional de resolução ou filtro de FPS.
- PTZ CGI e ONVIF com velocidade, fallback e parada preservados.
- Posição de referência na JA-A12 .114, com retorno manual ou periódico.
- Heartbeat ICMP e credenciais somente no backend.
- Sincronização UTC habilitada por padrão nas câmeras compatíveis, com seleção de fuso.

Configure IP, usuário e senha local nas opções, inicie o App e abra o painel. Use **Iniciar vídeo leve** para assistir e **Parar vídeo** antes de trocar a lente ou capturar frames. O vídeo exige navegador compatível com H.264 por MediaSource e não transmite áudio.

**Sincronizar horário automaticamente** vem habilitado. A checagem usa UTC do host, corrige diferenças acima de cinco segundos e confirma por ONVIF. Em **Fuso UTC da câmera**, selecione o offset desejado ou mantenha o fuso atual, o padrão. Reinicie após mudar as opções. Desligar a sincronização também suspende o ajuste de fuso.

Outros clientes RTSP podem disputar os recursos da câmera. A [documentação](DOCS.md) descreve opções, consultas e limites.
