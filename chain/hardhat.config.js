/**
 * Hardhat configuration for TwinCouncil's decision-receipt anchor.
 *
 * The chain exists for one purpose: making the hashes of an incident's
 * snapshot, selected plan, approval and audit log tamper-evident to someone
 * who does not trust our database. It stores no inventory, no orders and no
 * operational state — PostgreSQL remains the authoritative ledger, as the
 * specification requires.
 *
 * Run with: npx hardhat node
 * The first account's private key is the well-known Hardhat dev key already
 * present in .env as CHAIN_PRIVATE_KEY. It is a test key on a local network
 * and holds nothing of value.
 */
module.exports = {
  solidity: "0.8.24",
  networks: {
    hardhat: {
      chainId: 31337,
      // Mine immediately so anchoring a receipt does not block an incident
      // waiting for a block interval.
      mining: { auto: true, interval: 0 },
    },
  },
};
