package records

import "math"

// Startup is the startup record of a federate (see record_startup in benchmark.c), all values in nanoseconds.
type Startup struct {
	BootHW          int64 // raw platform time at the start of main()
	StartupHW       int64 // raw platform time in the startup reaction
	StartupPhysical int64 // clock-synchronized physical time in the startup reaction
	StartTime       int64 // logical time of the startup reaction (federation start time)
}

// bootSynced is the boot time converted to synchronized time using the clock offset at startup.
func (s *Startup) bootSynced() int64 { return s.StartupPhysical - (s.StartupHW - s.BootHW) }

// bootToStart is the time from boot (start of main) to the start of the federation.
func (s *Startup) bootToStart() int64 { return s.StartTime - s.bootSynced() }

// startupLag is the lag (physical - logical time) of the startup reaction.
func (s *Startup) startupLag() int64 { return s.StartupPhysical - s.StartTime }

// Table is <id>-startup.csv: the record and the values derived from it.
func (s *Startup) Table() Table {
	return Table{Suffix: "startup",
		Header: []string{"boot_hw", "startup_hw", "startup_physical", "start_time", "boot_synced", "boot_to_start",
			"startup_lag"},
		Rows: [][]string{{itoa(s.BootHW), itoa(s.StartupHW), itoa(s.StartupPhysical), itoa(s.StartTime),
			itoa(s.bootSynced()), itoa(s.bootToStart()), itoa(s.startupLag())}}}
}

// Shutdown is the shutdown record of a federate (see record_shutdown in benchmark.c), all times in nanoseconds. A
// federate without a shutdown record did not execute its shutdown reaction (or did not upload).
type Shutdown struct {
	ShutdownHW        int64 // raw platform time in the shutdown reaction
	ShutdownPhysical  int64 // clock-synchronized physical time in the shutdown reaction
	ShutdownTime      int64 // logical time of the shutdown tag
	ShutdownMicrostep int64 // microstep of the shutdown tag
	RequestPhysical   int64 // clock-synchronized physical time of the shutdown request (if requested)
	RequestTime       int64 // logical time of the shutdown request, math.MinInt64 (NEVER) if not requested
	RequestMicrostep  int64 // microstep of the shutdown request
}

// requested is true if this federate requested the shutdown.
func (s *Shutdown) requested() bool { return s.RequestTime != math.MinInt64 }

// shutdownLag is the lag (physical - logical time) of the shutdown reaction.
func (s *Shutdown) shutdownLag() int64 { return s.ShutdownPhysical - s.ShutdownTime }

// requestToShutdown is the physical time from the own shutdown request to the own shutdown reaction.
func (s *Shutdown) requestToShutdown() int64 { return s.ShutdownPhysical - s.RequestPhysical }

// Table is <id>-shutdown.csv: the record and the values derived from it. The request columns are empty if the
// federate did not request the shutdown.
func (s *Shutdown) Table() Table {
	req := s.requested()
	return Table{Suffix: "shutdown",
		Header: []string{"shutdown_hw", "shutdown_physical", "shutdown_time", "shutdown_microstep",
			"request_physical", "request_time", "request_microstep", "shutdown_lag", "request_to_shutdown"},
		Rows: [][]string{{itoa(s.ShutdownHW), itoa(s.ShutdownPhysical), itoa(s.ShutdownTime),
			itoa(s.ShutdownMicrostep), optional(req, s.RequestPhysical), optional(req, s.RequestTime),
			optional(req, s.RequestMicrostep), itoa(s.shutdownLag()), optional(req, s.requestToShutdown())}}}
}
