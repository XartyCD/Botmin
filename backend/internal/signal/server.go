package signal

import (
	"crypto/rand"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"log"
	"net"
	"net/http"
	"sort"
	"strings"
	"sync"
	"time"

	"botmin/internal/config"

	"golang.org/x/net/websocket"
)

type Msg struct {
	Type string          `json:"type"`
	ID   string          `json:"id,omitempty"`
	To   string          `json:"to,omitempty"`
	Room string          `json:"room,omitempty"`
	Data json.RawMessage `json:"data,omitempty"`
}

type AuthData struct {
	Token string `json:"token"`
}

type JoinData struct {
	Name string `json:"name,omitempty"`
}

type PeerInfo struct {
	PeerID string `json:"peer_id"`
	Name   string `json:"name,omitempty"`
	IP     string `json:"ip,omitempty"`
	LAN    string `json:"lan,omitempty"`
}

type PeerListData struct {
	Self  PeerInfo   `json:"self"`
	Peers []PeerInfo `json:"peers"`
}

const defaultRoom = "default"

type Server struct {
	mu        sync.RWMutex
	rooms     map[string]map[string]*Client
	members   map[string]*Member
	signalTok string
	allocator *IPAllocator
}

type Client struct {
	id   string
	name string
	ip   string
	lan  string

	ws   *websocket.Conn
	send chan Msg
}

type Member struct {
	PeerID   string    `json:"peer_id"`
	Name     string    `json:"name"`
	IP       string    `json:"ip,omitempty"`
	LAN      string    `json:"lan,omitempty"`
	Active   bool      `json:"active"`
	LastSeen time.Time `json:"last_seen"`
}

type IPAllocator struct {
	mu       sync.Mutex
	start    uint32
	end      uint32
	assigned map[string]string // peerID -> ip
	taken    map[string]string // ip -> peerID
}

func newIPAllocator(cidr string) (*IPAllocator, error) {
	ip, ipNet, err := net.ParseCIDR(cidr)
	if err != nil {
		return nil, fmt.Errorf("invalid SIGNAL_TUN_CIDR: %w", err)
	}
	ip = ip.To4()
	if ip == nil {
		return nil, errors.New("SIGNAL_TUN_CIDR must be IPv4")
	}
	ones, bits := ipNet.Mask.Size()
	hostBits := bits - ones
	if hostBits < 2 {
		return nil, errors.New("SIGNAL_TUN_CIDR too small")
	}
	networkBase := ipToUint32(ip)
	total := uint32(1) << uint32(hostBits)
	first := networkBase + 1
	last := networkBase + total - 2
	return &IPAllocator{
		start:    first,
		end:      last,
		assigned: make(map[string]string),
		taken:    make(map[string]string),
	}, nil
}

func (a *IPAllocator) Allocate(peerID string) (string, error) {
	a.mu.Lock()
	defer a.mu.Unlock()
	if ip, ok := a.assigned[peerID]; ok {
		return ip, nil
	}
	for addr := a.start; addr <= a.end; addr++ {
		s := uint32ToIP(addr).String()
		if _, used := a.taken[s]; used {
			continue
		}
		a.assigned[peerID] = s
		a.taken[s] = peerID
		return s, nil
	}
	return "", errors.New("no available tunnel addresses")
}

func (a *IPAllocator) Release(peerID string) {
	a.mu.Lock()
	defer a.mu.Unlock()
	ip, ok := a.assigned[peerID]
	if !ok {
		return
	}
	delete(a.assigned, peerID)
	delete(a.taken, ip)
}

func ipToUint32(ip net.IP) uint32 {
	ip = ip.To4()
	if ip == nil {
		return 0
	}
	return uint32(ip[0])<<24 | uint32(ip[1])<<16 | uint32(ip[2])<<8 | uint32(ip[3])
}

func uint32ToIP(v uint32) net.IP {
	return net.IPv4(byte(v>>24), byte(v>>16), byte(v>>8), byte(v))
}

type errorResponse struct {
	Error string `json:"error"`
}

func NewServer(cfg *config.Config) (*Server, error) {
	alloc, err := newIPAllocator(cfg.TunnelCIDR)
	if err != nil {
		return nil, err
	}
	return &Server{
		rooms:     make(map[string]map[string]*Client),
		members:   make(map[string]*Member),
		signalTok: cfg.SignalToken,
		allocator: alloc,
	}, nil
}

func (s *Server) HandleWS(ws *websocket.Conn) {
	peerID, err := genPeerID()
	if err != nil {
		_ = ws.Close()
		return
	}
	c := &Client{
		id:   peerID,
		ip:   remoteIP(ws.Request()),
		ws:   ws,
		send: make(chan Msg, 64),
	}
	defer func() {
		s.removeClient(c)
		close(c.send)
		_ = ws.Close()
	}()

	done := make(chan struct{})
	go func() {
		defer close(done)
		for msg := range c.send {
			if err := websocket.JSON.Send(ws, msg); err != nil {
				return
			}
		}
	}()

	ws.SetReadDeadline(time.Now().Add(15 * time.Second))
	var first Msg
	if err := websocket.JSON.Receive(ws, &first); err != nil || first.Type != "auth" {
		return
	}
	var ad AuthData
	if err := json.Unmarshal(first.Data, &ad); err != nil {
		return
	}
	if err := s.authenticate(ad.Token); err != nil {
		_ = websocket.JSON.Send(ws, Msg{Type: "error", Data: mustJSON(map[string]any{"message": "auth failed"})})
		return
	}
	_ = websocket.JSON.Send(ws, Msg{Type: "welcome", Data: mustJSON(map[string]any{"peer_id": c.id})})
	ws.SetReadDeadline(time.Time{})

	for {
		var msg Msg
		if err := websocket.JSON.Receive(ws, &msg); err != nil {
			return
		}
		switch msg.Type {
		case "join":
			var jd JoinData
			if err := json.Unmarshal(msg.Data, &jd); err != nil {
				c.send <- Msg{Type: "error", Data: mustJSON(map[string]any{"message": "bad join"})}
				continue
			}
			c.name = jd.Name
			ipAddr, err := s.allocator.Allocate(c.id)
			if err != nil {
				c.send <- Msg{Type: "error", Data: mustJSON(map[string]any{"message": err.Error()})}
				continue
			}
			c.lan = ipAddr
			s.addClient(c)
			if c.name != "" {
				s.setMemberStatus(c.id, c.name, c.ip, c.lan, true)
			}
			peers := s.peersExcept(c.id)
			selfInfo := PeerInfo{PeerID: c.id, Name: c.name, IP: c.ip, LAN: c.lan}
			c.send <- Msg{
				Type: "peer_list",
				Data: mustJSON(PeerListData{Self: selfInfo, Peers: peers}),
			}
			s.broadcast(c.id, Msg{
				Type: "peer_joined",
				Data: mustJSON(selfInfo),
			})

		case "offer", "answer", "candidate", "tun_data":
			// broadcast tunnel packets if no specific target
			if msg.Type == "tun_data" && msg.To == "" {
				s.broadcast(c.id, Msg{
					Type: msg.Type,
					Data: mustJSON(map[string]any{
						"from": c.id,
						"body": json.RawMessage(msg.Data),
					}),
				})
				continue
			}
			if msg.To == "" {
				c.send <- Msg{Type: "error", Data: mustJSON(map[string]any{"message": "no target"})}
				continue
			}
			dst, ok := s.getPeer(msg.To)
			if !ok {
				c.send <- Msg{Type: "error", Data: mustJSON(map[string]any{"message": "peer not found"})}
				continue
			}
			fwd := Msg{
				Type: msg.Type,
			}
			fwd.Data = mustJSON(map[string]any{
				"from": c.id,
				"body": json.RawMessage(msg.Data),
			})
			select {
			case dst.send <- fwd:
			default:
				c.send <- Msg{Type: "error", Data: mustJSON(map[string]any{"message": "peer busy"})}
			}

		case "ping":
			c.send <- Msg{Type: "pong"}

		default:
			c.send <- Msg{Type: "error", Data: mustJSON(map[string]any{"message": "unknown type"})}
		}
	}
}

func (s *Server) PresenceHandler(w http.ResponseWriter, r *http.Request) {
	if err := s.apiAuth(r); err != nil {
		writeJSON(w, http.StatusUnauthorized, errorResponse{Error: err.Error()})
		return
	}
	if r.Method != http.MethodGet {
		w.Header().Set("Allow", http.MethodGet)
		w.WriteHeader(http.StatusMethodNotAllowed)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"room":    defaultRoom,
		"members": s.membersSnapshot(),
	})
}

func (s *Server) addClient(c *Client) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.rooms[defaultRoom] == nil {
		s.rooms[defaultRoom] = make(map[string]*Client)
	}
	s.rooms[defaultRoom][c.id] = c
}

func (s *Server) removeClient(c *Client) {
	s.mu.Lock()
	m := s.rooms[defaultRoom]
	var peers []*Client
	if m != nil {
		delete(m, c.id)
		peers = make([]*Client, 0, len(m))
		for id, cl := range m {
			if id == c.id {
				continue
			}
			peers = append(peers, cl)
		}
	}
	s.mu.Unlock()
	s.allocator.Release(c.id)
	if c.name != "" {
		s.setMemberStatus(c.id, c.name, c.ip, c.lan, false)
	}
	if len(peers) > 0 {
		msg := Msg{
			Type: "peer_left",
			Data: mustJSON(map[string]string{"peer_id": c.id}),
		}
		for _, cl := range peers {
			select {
			case cl.send <- msg:
			default:
			}
		}
	}
}

func (s *Server) peersExcept(except string) []PeerInfo {
	s.mu.RLock()
	defer s.mu.RUnlock()

	m := s.rooms[defaultRoom]
	if m == nil {
		return nil
	}
	out := make([]PeerInfo, 0, len(m))
	for id, c := range m {
		if id == except {
			continue
		}
		out = append(out, PeerInfo{PeerID: id, Name: c.name, IP: c.ip, LAN: c.lan})
	}
	return out
}

func (s *Server) getPeer(peerID string) (*Client, bool) {
	s.mu.RLock()
	defer s.mu.RUnlock()

	m := s.rooms[defaultRoom]
	if m == nil {
		return nil, false
	}
	c, ok := m[peerID]
	return c, ok
}

func (s *Server) broadcast(except string, msg Msg) {
	s.mu.RLock()
	defer s.mu.RUnlock()

	m := s.rooms[defaultRoom]
	for id, c := range m {
		if id == except {
			continue
		}
		select {
		case c.send <- msg:
		default:
		}
	}
}

func (s *Server) setMemberStatus(peerID, name, ip, lan string, active bool) {
	if peerID == "" {
		return
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	m := s.members[peerID]
	if m == nil {
		m = &Member{PeerID: peerID}
		s.members[peerID] = m
	}
	m.Name = name
	if ip != "" {
		m.IP = ip
	}
	if lan != "" {
		m.LAN = lan
	}
	m.Active = active
	m.LastSeen = time.Now().UTC()
}

func (s *Server) membersSnapshot() []Member {
	s.mu.RLock()
	defer s.mu.RUnlock()
	if len(s.members) == 0 {
		return nil
	}
	out := make([]Member, 0, len(s.members))
	for _, m := range s.members {
		out = append(out, *m)
	}
	sort.Slice(out, func(i, j int) bool {
		if out[i].Active == out[j].Active {
			return out[i].Name < out[j].Name
		}
		return out[i].Active && !out[j].Active
	})
	return out
}

func (s *Server) authenticate(token string) error {
	if s.signalTok == "" {
		return errors.New("SIGNAL_TOKEN is not configured")
	}
	if token != s.signalTok {
		return errors.New("invalid token")
	}
	return nil
}

func (s *Server) apiAuth(r *http.Request) error {
	token := r.Header.Get("X-Signal-Token")
	if token == "" {
		token = r.URL.Query().Get("token")
	}
	if token == "" {
		return errors.New("missing token")
	}
	if token != s.signalTok {
		return errors.New("invalid token")
	}
	return nil
}

func genPeerID() (string, error) {
	var b [18]byte
	if _, err := rand.Read(b[:]); err != nil {
		return "", err
	}
	return base64.RawURLEncoding.EncodeToString(b[:]), nil
}

func genNetworkID() string {
	var b [6]byte
	if _, err := rand.Read(b[:]); err != nil {
		return fmt.Sprintf("net%d", time.Now().UnixNano())
	}
	return hex.EncodeToString(b[:])
}

func isValidNetworkID(id string) bool {
	if len(id) < 3 || len(id) > 32 {
		return false
	}
	for _, r := range id {
		if (r < 'a' || r > 'z') && (r < '0' || r > '9') && r != '-' {
			return false
		}
	}
	return true
}

func remoteIP(r *http.Request) string {
	if r == nil {
		return ""
	}
	host, _, err := net.SplitHostPort(r.RemoteAddr)
	if err != nil {
		return r.RemoteAddr
	}
	return host
}

func writeJSON(w http.ResponseWriter, status int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	if err := json.NewEncoder(w).Encode(v); err != nil {
		log.Printf("writeJSON error: %v", err)
	}
}

func parseBearer(h string) string {
	h = strings.TrimSpace(h)
	if h == "" {
		return ""
	}
	parts := strings.SplitN(h, " ", 2)
	if len(parts) != 2 {
		return ""
	}
	if !strings.EqualFold(parts[0], "Bearer") {
		return ""
	}
	return strings.TrimSpace(parts[1])
}

func mustJSON(v any) json.RawMessage {
	b, _ := json.Marshal(v)
	return b
}
