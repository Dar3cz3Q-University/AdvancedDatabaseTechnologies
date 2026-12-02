# Project Requirements

## Theoretical Part

1. **Goal and scope** – a clearly defined topic and scope of analysis.
2. **Description of the selected database management systems (DBMS).**
3. **Advantages and disadvantages of the selected databases**, including features and limitations.
4. **Fault tolerance, security, migrations, integrations and scalability.**
5. **Business use cases** of the selected DBMS.

## Databases and Data

6. **Comparison of at least 4 database systems**:
   - 2 relational systems,
   - 2 non-relational systems.
7. **At least two different data models**, e.g. relational, document, graph (depending on the selected database engine).
8. **Dataset description** – at least **10 tables** in the relational system.

## Test Application

9. **Short description of the test application**, covering:
   - requirements definition,
   - technologies and tools used,
   - description of how the application works.

## Performance Tests

10. **Description of the performance tests** and a comparison of CRUD operations for:
    - small,
    - medium,
    - large datasets

    (e.g. 500,000, 1,000,000, 10,000,000 records).
11. **At least 24 different test scenarios**, including a minimum of **6 scenarios per CRUD operation**.
12. **Average of at least 3 runs** for each of the 24 test scenarios.
13. **Use of indexes** in the databases.
14. **Comparison of test results before and after applying indexes.**
15. **Query plan analysis** (e.g. using `EXPLAIN`).

## Advanced Elements

16. **At least two** of the following:
    - **Scalability tests** (concurrent queries, multiple users).
    - **Security analysis** (roles, permissions, encryption) and its impact on CRUD operations.
    - **Use of semi-structured data** (e.g. JSON, documents) and its storage in the selected database engine.
    - **Automation of tests and result generation.**
17. **Formulation and verification of one research hypothesis** (your own or one proposed by the instructor). Examples:
    - **H1: Indexes and performance** – Using indexes significantly improves `SELECT` performance at the cost of reduced `INSERT` and `UPDATE` performance.
    - **H2: Impact of data size** – Performance differences between database engines grow as the number of records increases.
    - **H3: Normalization vs. denormalization** – Denormalization improves read query performance at the cost of data-modifying operations.

## Results

18. **Extended analysis of results and conclusions.**
19. **Presentation of test results** as a description and visualizations (e.g. charts), delivered as **a written report and a presentation**.
