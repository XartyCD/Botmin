package config

import (
	"errors"
	"log"
	"os"
	"strings"
	"sync"

	"github.com/joho/godotenv"
)

// Config is a fully parsed server configuration.
type Config struct {
	Addr        string
	SignalToken string
	TunnelCIDR  string
}

// Load reads configuration from environment variables.
func Load() (*Config, error) {
	loadEnvFile()
	cfg := &Config{
		Addr:        getenv("SIGNAL_ADDR", ":8080"),
		SignalToken: strings.TrimSpace(os.Getenv("SIGNAL_TOKEN")),
		TunnelCIDR:  getenv("SIGNAL_TUN_CIDR", "10.55.0.0/24"),
	}
	if cfg.SignalToken == "" {
		return nil, errors.New("SIGNAL_TOKEN must be set")
	}
	if cfg.TunnelCIDR == "" {
		return nil, errors.New("SIGNAL_TUN_CIDR must be set")
	}
	return cfg, nil
}

func getenv(k, def string) string {
	if v := strings.TrimSpace(os.Getenv(k)); v != "" {
		return v
	}
	return def
}

var envOnce sync.Once

func loadEnvFile() {
	envOnce.Do(func() {
		if err := godotenv.Load(); err != nil {
			var pathErr *os.PathError
			if errors.As(err, &pathErr) {
				return
			}
			log.Printf("config: failed to load .env: %v", err)
		}
	})
}
