/*
 * JournalRef.java - a short reference to one journal (its id and recipe name).
 */
package com.hawkx3.ledger.service;

import java.util.UUID;

public record JournalRef(UUID id, String kind) {} // kind = recipe name, e.g. ON_US.
