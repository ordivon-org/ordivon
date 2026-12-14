-------------------- MODULE WorkspaceClaimOrderMatrix --------------------
EXTENDS WorkspaceCrossDatabaseClaimR1, Sequences

\* These rows are the consumer's operation order, admission bits, physical
\* phase and surviving request identities. Clocks and generated claim UUIDs
\* may be renamed, but per-key replies and durable holdings may not.
\* A and B are distinct original Run keys for the same physical Workspace.
Rows ==
  { << <<"A", "B">>, <<TRUE, TRUE>>,  "open",   {"runA", "runB"} >>,
    << <<"B", "A">>, <<TRUE, TRUE>>,  "open",   {"runA", "runB"} >>,
    << <<"A", "C">>, <<TRUE, FALSE>>, "open",   {"runA"} >>,
    << <<"C", "A">>, <<TRUE, FALSE>>, "closed", {} >> }

BothOrders(x,y) == {<<x,y>>, <<y,x>>}
Subjects == BothOrders("A","B") \cup BothOrders("A","C")
ASSUME {r[1] : r \in Rows} = Subjects /\ Cardinality(Rows) = Cardinality(Subjects)

VARIABLE row, admissions
allVars == <<vars, row, admissions>>
OrderInit == Init /\ row \in Rows /\ admissions = <<>>
OwnerEffect(operation) ==
  CASE operation = "A" -> NativeReserve("runA","wa")
    [] operation = "B" -> NativeReserve("runB","wa")
    [] operation = "C" -> NativeClose
    [] OTHER -> FALSE

OrderNext ==
  IF \E r \in RunIds: harness[r] = "absent"
  THEN /\ \E r \in RunIds: HarnessPrepare(r,"wa")
       /\ UNCHANGED <<row, admissions>>
  ELSE IF Len(admissions) < Len(row[1])
       THEN LET effect == row[1][Len(admissions)+1] IN
            /\ IF ENABLED OwnerEffect(effect)
               THEN /\ OwnerEffect(effect)
                    /\ admissions' = Append(admissions, TRUE)
               ELSE /\ UNCHANGED vars
                    /\ admissions' = Append(admissions, FALSE)
            /\ UNCHANGED row
       ELSE UNCHANGED allVars

OrderSpec == OrderInit /\ [][OrderNext]_allVars /\ WF_allVars(OrderNext)
Done == Len(admissions) = Len(row[1])
OrderOutcomes ==
  Done => /\ admissions = row[2]
          /\ phase = row[3]
          /\ {r \in RunIds : claim[r] = "reserved"} = row[4]
\* Fairness applies only to this finite test driver, not PostgreSQL or users.
EveryChosenOrderFinishes == <>Done
=============================================================================
