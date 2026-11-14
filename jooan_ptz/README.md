# JOOAN Local Control

![JOOAN Local Control](logo.png)

Controle local de câmeras JOOAN/CAM720 pelo Home Assistant.

- Informações essenciais no topo, sem painéis de configurações brutas.
- Duas lentes com captura manual e vídeo do substream original, uma lente por vez.
- H.264 sem recompressão, redução adicional de resolução ou filtro de FPS.
- PTZ CGI e ONVIF com velocidade, fallback e parada preservados.
- Heartbeat ICMP e credenciais somente no backend.
- Sincronização UTC opcional para JA-A12 / 05.02.31.114.

Configure IP, usuário e senha local nas opções, inicie o App e abra o painel. Use **Iniciar vídeo leve** para assistir e **Parar vídeo** antes de trocar a lente ou capturar frames. O vídeo exige navegador compatível com H.264 por MediaSource e não transmite áudio.

Para acertar o relógio, ative **Sincronizar horário automaticamente**. A checagem usa UTC do host, corrige diferenças acima de cinco segundos e confirma por ONVIF, sem mudar o fuso.

Outros clientes RTSP podem disputar os recursos da câmera. A [documentação](DOCS.md) descreve opções, consultas e limites.
