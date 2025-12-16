package main

import (
	"context"
	"errors"
	"log"
	"net"
	"net/http"
	"os"
	osSignal "os/signal"
	"time"

	"botmin/internal/config"
	signalserver "botmin/internal/signal"

	"golang.org/x/net/websocket"
)

func main() {
	cfg, err := config.Load()
	if err != nil {
		log.Fatal(err)
	}

	srv, err := signalserver.NewServer(cfg)
	if err != nil {
		log.Fatal(err)
	}

	wsServer := websocket.Server{
		Handler:   srv.HandleWS,
		Handshake: allowAnyOriginHandshake,
	}

	mux := http.NewServeMux()
	mux.Handle("/ws", wsServer)
	mux.HandleFunc("/healthz", func(w http.ResponseWriter, r *http.Request) {
		_, _ = w.Write([]byte("ok"))
	})
	mux.HandleFunc("/presence", srv.PresenceHandler)

	httpSrv := &http.Server{
		Addr:              cfg.Addr,
		Handler:           logRequests(mux),
		ReadHeaderTimeout: 5 * time.Second,
	}

	ln, err := net.Listen("tcp", cfg.Addr)
	if err != nil {
		log.Fatal(err)
	}
	log.Printf("signal server listening on %s", cfg.Addr)

	ctx, stop := osSignal.NotifyContext(context.Background(), os.Interrupt)
	defer stop()

	go func() {
		<-ctx.Done()
		shutdownCtx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		_ = httpSrv.Shutdown(shutdownCtx)
	}()

	if err := httpSrv.Serve(ln); err != nil && !errors.Is(err, http.ErrServerClosed) {
		log.Fatal(err)
	}
	log.Printf("stopped")
}

func logRequests(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		ip, _, _ := net.SplitHostPort(r.RemoteAddr)
		log.Printf("%s %s from %s", r.Method, r.URL.Path, ip)
		next.ServeHTTP(w, r)
	})
}

func allowAnyOriginHandshake(cfg *websocket.Config, req *http.Request) error {
	return nil
}
